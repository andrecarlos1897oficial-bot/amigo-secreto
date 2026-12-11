"""Camada de persistência híbrida: Firebase Cloud Firestore (produção) e SQLite (local)."""

from __future__ import annotations

import base64
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "amigo_secreto.db"
LOCAL_SERVICE_ACCOUNT = BASE_DIR / "serviceAccountKey.json"

_FIRESTORE_CLIENT: Any | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def use_firestore() -> bool:
    """Usa Cloud Firestore quando credenciais Firebase estão configuradas."""
    if os.environ.get("AMIGO_SECRETO_DB"):
        return False
    return bool(
        os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
        or LOCAL_SERVICE_ACCOUNT.exists()
    )


def set_firestore_client(client: Any | None) -> None:
    """Permite injetar um cliente Firestore em testes automatizados."""
    global _FIRESTORE_CLIENT
    _FIRESTORE_CLIENT = client


def _parse_service_account_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text.startswith("{"):
        text = base64.b64decode(text).decode("utf-8")
    return json.loads(text)


def get_firestore_client() -> Any:
    global _FIRESTORE_CLIENT
    if _FIRESTORE_CLIENT is not None:
        return _FIRESTORE_CLIENT

    import firebase_admin
    from firebase_admin import credentials, firestore

    if not firebase_admin._apps:
        raw_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
        if raw_json:
            cred = credentials.Certificate(_parse_service_account_json(raw_json))
        else:
            cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
            if not cred_path and LOCAL_SERVICE_ACCOUNT.exists():
                cred_path = str(LOCAL_SERVICE_ACCOUNT)
            cred = credentials.Certificate(cred_path)
        firebase_admin.initialize_app(cred)

    _FIRESTORE_CLIENT = firestore.client()
    return _FIRESTORE_CLIENT


# =============================================================================
# SQLite helpers (fallback local / desenvolvimento offline)
# =============================================================================

def get_db_path() -> Path:
    env_path = os.environ.get("AMIGO_SECRETO_DB")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _init_sqlite() -> None:
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_token TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                event_date TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                budget TEXT NOT NULL DEFAULT '',
                drawn_at TEXT,
                draw_round INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                wishlist TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS restrictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                participant_a_id INTEGER NOT NULL,
                participant_b_id INTEGER NOT NULL,
                UNIQUE (group_id, participant_a_id, participant_b_id),
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY (participant_a_id) REFERENCES participants(id) ON DELETE CASCADE,
                FOREIGN KEY (participant_b_id) REFERENCES participants(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                giver_id INTEGER NOT NULL UNIQUE,
                receiver_id INTEGER NOT NULL,
                reveal_token TEXT NOT NULL UNIQUE,
                viewed_at TEXT,
                FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
                FOREIGN KEY (giver_id) REFERENCES participants(id) ON DELETE CASCADE,
                FOREIGN KEY (receiver_id) REFERENCES participants(id) ON DELETE CASCADE
            );
            """
        )
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(participants)").fetchall()
        }
        if "phone" not in columns:
            conn.execute(
                "ALTER TABLE participants ADD COLUMN phone TEXT NOT NULL DEFAULT ''"
            )


# =============================================================================
# Firestore helpers
# =============================================================================

def _fs_group_ref(group_id: str) -> Any:
    return get_firestore_client().collection("groups").document(str(group_id))


def _fs_get_group_doc(group_id: str) -> dict[str, Any] | None:
    snap = _fs_group_ref(group_id).get()
    if not snap.exists:
        return None
    data = dict(snap.to_dict() or {})
    data["id"] = snap.id
    data["admin_token"] = snap.id
    return data


def _fs_clear_reveals(group_id: str, old_assignments: list[dict[str, Any]]) -> None:
    reveals_col = get_firestore_client().collection("reveals")
    for item in old_assignments:
        token = item.get("reveal_token")
        if token:
            reveals_col.document(token).delete()


# =============================================================================
# Public API (transparente entre Firestore e SQLite)
# =============================================================================

def init_db() -> None:
    if use_firestore():
        get_firestore_client()
        return
    _init_sqlite()


def create_group(
    name: str,
    event_date: str = "",
    location: str = "",
    budget: str = "",
) -> dict[str, Any]:
    token = secrets.token_urlsafe(12)
    now = _utc_now()

    if use_firestore():
        doc = {
            "admin_token": token,
            "name": name.strip(),
            "event_date": event_date.strip(),
            "location": location.strip(),
            "budget": budget.strip(),
            "drawn_at": None,
            "draw_round": 0,
            "created_at": now,
            "next_participant_id": 1,
            "next_restriction_id": 1,
            "participants": [],
            "restrictions": [],
            "assignments": [],
        }
        _fs_group_ref(token).set(doc)
        result = dict(doc)
        result["id"] = token
        return result

    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO groups (admin_token, name, event_date, location, budget, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (token, name.strip(), event_date.strip(), location.strip(), budget.strip(), now),
        )
        row = conn.execute(
            "SELECT * FROM groups WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return dict(row)


def get_group_by_token(admin_token: str) -> dict[str, Any] | None:
    if use_firestore():
        return _fs_get_group_doc(admin_token)

    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM groups WHERE admin_token = ?", (admin_token,)
        ).fetchone()
    return dict(row) if row else None


def list_groups_by_tokens(tokens: list[str], limit: int = 12) -> list[dict[str, Any]]:
    """Retorna apenas os grupos cujos admin_tokens pertencem à sessão atual."""
    unique_tokens = [t for t in dict.fromkeys(tokens) if t][:limit]
    if not unique_tokens:
        return []

    if use_firestore():
        items: list[dict[str, Any]] = []
        for token in unique_tokens:
            doc = _fs_get_group_doc(token)
            if doc:
                doc["participant_count"] = len(doc.get("participants", []))
                items.append(doc)
        return items

    placeholders = ",".join("?" for _ in unique_tokens)
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                g.*,
                (SELECT COUNT(*) FROM participants p WHERE p.group_id = g.id) AS participant_count
            FROM groups g
            WHERE g.admin_token IN ({placeholders})
            """,
            unique_tokens,
        ).fetchall()
    by_token = {r["admin_token"]: dict(r) for r in rows}
    return [by_token[t] for t in unique_tokens if t in by_token]


def list_recent_groups(limit: int = 8) -> list[dict[str, Any]]:
    if use_firestore():
        snaps = get_firestore_client().collection("groups").stream()
        items: list[dict[str, Any]] = []
        for snap in snaps:
            data = dict(snap.to_dict() or {})
            data["id"] = snap.id
            data["admin_token"] = snap.id
            data["participant_count"] = len(data.get("participants", []))
            items.append(data)
        items.sort(key=lambda g: g.get("created_at", ""), reverse=True)
        return items[:limit]

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                g.*,
                (SELECT COUNT(*) FROM participants p WHERE p.group_id = g.id) AS participant_count
            FROM groups g
            ORDER BY g.id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def update_group(
    group_id: int | str,
    name: str,
    event_date: str = "",
    location: str = "",
    budget: str = "",
) -> None:
    if use_firestore():
        _fs_group_ref(str(group_id)).update(
            {
                "name": name.strip(),
                "event_date": event_date.strip(),
                "location": location.strip(),
                "budget": budget.strip(),
            }
        )
        return

    with get_connection() as conn:
        conn.execute(
            """
            UPDATE groups
            SET name = ?, event_date = ?, location = ?, budget = ?
            WHERE id = ?
            """,
            (name.strip(), event_date.strip(), location.strip(), budget.strip(), group_id),
        )


def delete_group(group_id: int | str) -> None:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if doc:
            _fs_clear_reveals(str(group_id), doc.get("assignments", []))
            _fs_group_ref(str(group_id)).delete()
        return

    with get_connection() as conn:
        conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))


def list_participants(group_id: int | str) -> list[dict[str, Any]]:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return []
        return sorted(doc.get("participants", []), key=lambda p: p["id"])

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM participants
            WHERE group_id = ?
            ORDER BY id ASC
            """,
            (group_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_participant(
    group_id: int | str,
    name: str,
    wishlist: str = "",
    phone: str = "",
) -> dict[str, Any]:
    now = _utc_now()

    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            raise ValueError("Grupo não encontrado.")
        new_id = int(doc.get("next_participant_id", 1))
        participant = {
            "id": new_id,
            "group_id": str(group_id),
            "name": name.strip(),
            "wishlist": wishlist.strip(),
            "phone": phone.strip(),
            "created_at": now,
        }
        participants = list(doc.get("participants", []))
        participants.append(participant)
        old_assignments = doc.get("assignments", [])
        if old_assignments:
            _fs_clear_reveals(str(group_id), old_assignments)
        _fs_group_ref(str(group_id)).update(
            {
                "participants": participants,
                "next_participant_id": new_id + 1,
                "assignments": [],
                "drawn_at": None,
            }
        )
        return participant

    with get_connection() as conn:
        cur = conn.execute(
            """
            INSERT INTO participants (group_id, name, wishlist, phone, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (group_id, name.strip(), wishlist.strip(), phone.strip(), now),
        )
        conn.execute("DELETE FROM assignments WHERE group_id = ?", (group_id,))
        conn.execute("UPDATE groups SET drawn_at = NULL WHERE id = ?", (group_id,))
        row = conn.execute(
            "SELECT * FROM participants WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
    return dict(row)


def update_participant(
    group_id: int | str,
    participant_id: int,
    name: str,
    wishlist: str = "",
    phone: str = "",
) -> bool:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return False
        participants = list(doc.get("participants", []))
        updated = False
        for p in participants:
            if p["id"] == participant_id:
                p["name"] = name.strip()
                p["wishlist"] = wishlist.strip()
                p["phone"] = phone.strip()
                updated = True
                break
        if updated:
            _fs_group_ref(str(group_id)).update({"participants": participants})
        return updated

    with get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE participants
            SET name = ?, wishlist = ?, phone = ?
            WHERE id = ? AND group_id = ?
            """,
            (name.strip(), wishlist.strip(), phone.strip(), participant_id, group_id),
        )
    return cur.rowcount > 0


def remove_participant(group_id: int | str, participant_id: int) -> bool:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return False
        participants = doc.get("participants", [])
        remaining = [p for p in participants if p["id"] != participant_id]
        if len(remaining) == len(participants):
            return False
        restrictions = [
            r
            for r in doc.get("restrictions", [])
            if r["participant_a_id"] != participant_id
            and r["participant_b_id"] != participant_id
        ]
        old_assignments = doc.get("assignments", [])
        if old_assignments:
            _fs_clear_reveals(str(group_id), old_assignments)
        _fs_group_ref(str(group_id)).update(
            {
                "participants": remaining,
                "restrictions": restrictions,
                "assignments": [],
                "drawn_at": None,
            }
        )
        return True

    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM participants WHERE id = ? AND group_id = ?",
            (participant_id, group_id),
        )
        if cur.rowcount > 0:
            conn.execute("DELETE FROM assignments WHERE group_id = ?", (group_id,))
            conn.execute("UPDATE groups SET drawn_at = NULL WHERE id = ?", (group_id,))
            return True
    return False


def list_restrictions(group_id: int | str) -> list[dict[str, Any]]:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return []
        by_id = {p["id"]: p["name"] for p in doc.get("participants", [])}
        result: list[dict[str, Any]] = []
        for r in doc.get("restrictions", []):
            a_name = by_id.get(r["participant_a_id"])
            b_name = by_id.get(r["participant_b_id"])
            if a_name and b_name:
                result.append(
                    {
                        "id": r["id"],
                        "participant_a_id": r["participant_a_id"],
                        "participant_b_id": r["participant_b_id"],
                        "participant_a_name": a_name,
                        "participant_b_name": b_name,
                    }
                )
        return sorted(result, key=lambda item: item["id"])

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                r.id,
                r.participant_a_id,
                r.participant_b_id,
                pa.name AS participant_a_name,
                pb.name AS participant_b_name
            FROM restrictions r
            JOIN participants pa ON pa.id = r.participant_a_id
            JOIN participants pb ON pb.id = r.participant_b_id
            WHERE r.group_id = ?
            ORDER BY r.id ASC
            """,
            (group_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_restriction(group_id: int | str, a_id: int, b_id: int) -> tuple[bool, str]:
    if a_id == b_id:
        return False, "Selecione duas pessoas diferentes para criar uma restrição."

    low, high = (a_id, b_id) if a_id < b_id else (b_id, a_id)

    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return False, "Grupo não encontrado."
        ids = {p["id"] for p in doc.get("participants", [])}
        if low not in ids or high not in ids:
            return False, "Participantes inválidos para este grupo."
        restrictions = list(doc.get("restrictions", []))
        if any(
            r["participant_a_id"] == low and r["participant_b_id"] == high
            for r in restrictions
        ):
            return False, "Essa restrição já existe."
        new_id = int(doc.get("next_restriction_id", 1))
        restrictions.append(
            {
                "id": new_id,
                "participant_a_id": low,
                "participant_b_id": high,
            }
        )
        _fs_group_ref(str(group_id)).update(
            {
                "restrictions": restrictions,
                "next_restriction_id": new_id + 1,
            }
        )
        return True, "Restrição adicionada."

    with get_connection() as conn:
        count = conn.execute(
            """
            SELECT COUNT(*) FROM participants
            WHERE group_id = ? AND id IN (?, ?)
            """,
            (group_id, low, high),
        ).fetchone()[0]
        if count != 2:
            return False, "Participantes inválidos para este grupo."

        try:
            conn.execute(
                """
                INSERT INTO restrictions (group_id, participant_a_id, participant_b_id)
                VALUES (?, ?, ?)
                """,
                (group_id, low, high),
            )
        except sqlite3.IntegrityError:
            return False, "Essa restrição já existe."

    return True, "Restrição adicionada."


def remove_restriction(group_id: int | str, restriction_id: int) -> bool:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return False
        restrictions = doc.get("restrictions", [])
        remaining = [r for r in restrictions if r["id"] != restriction_id]
        if len(remaining) == len(restrictions):
            return False
        _fs_group_ref(str(group_id)).update({"restrictions": remaining})
        return True

    with get_connection() as conn:
        cur = conn.execute(
            "DELETE FROM restrictions WHERE id = ? AND group_id = ?",
            (restriction_id, group_id),
        )
    return cur.rowcount > 0


def get_current_mapping(group_id: int | str) -> dict[int, int]:
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return {}
        return {
            int(a["giver_id"]): int(a["receiver_id"])
            for a in doc.get("assignments", [])
        }

    with get_connection() as conn:
        rows = conn.execute(
            "SELECT giver_id, receiver_id FROM assignments WHERE group_id = ?",
            (group_id,),
        ).fetchall()
    return {r["giver_id"]: r["receiver_id"] for r in rows}


def save_assignments(group_id: int | str, mapping: dict[int, int]) -> int:
    now = _utc_now()

    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            raise ValueError("Grupo não encontrado.")
        old_assignments = doc.get("assignments", [])
        if old_assignments:
            _fs_clear_reveals(str(group_id), old_assignments)

        new_round = int(doc.get("draw_round", 0)) + 1
        new_assignments: list[dict[str, Any]] = []
        reveals_col = get_firestore_client().collection("reveals")

        for giver_id, receiver_id in mapping.items():
            reveal_token = secrets.token_urlsafe(16)
            new_assignments.append(
                {
                    "giver_id": int(giver_id),
                    "receiver_id": int(receiver_id),
                    "reveal_token": reveal_token,
                    "viewed_at": None,
                }
            )
            reveals_col.document(reveal_token).set(
                {
                    "reveal_token": reveal_token,
                    "group_token": str(group_id),
                    "giver_id": int(giver_id),
                    "receiver_id": int(receiver_id),
                    "viewed_at": None,
                    "draw_round": new_round,
                }
            )

        _fs_group_ref(str(group_id)).update(
            {
                "assignments": new_assignments,
                "drawn_at": now,
                "draw_round": new_round,
            }
        )
        return new_round

    with get_connection() as conn:
        conn.execute("DELETE FROM assignments WHERE group_id = ?", (group_id,))
        for giver_id, receiver_id in mapping.items():
            reveal_token = secrets.token_urlsafe(16)
            conn.execute(
                """
                INSERT INTO assignments (group_id, giver_id, receiver_id, reveal_token)
                VALUES (?, ?, ?, ?)
                """,
                (group_id, giver_id, receiver_id, reveal_token),
            )
        conn.execute(
            """
            UPDATE groups
            SET drawn_at = ?, draw_round = draw_round + 1
            WHERE id = ?
            """,
            (now, group_id),
        )
        new_round = conn.execute(
            "SELECT draw_round FROM groups WHERE id = ?", (group_id,)
        ).fetchone()[0]
    return int(new_round)


def get_assignments_summary(group_id: int | str) -> list[dict[str, Any]]:
    """Retorna os links de revelação sem expor quem tirou quem."""
    if use_firestore():
        doc = _fs_get_group_doc(str(group_id))
        if not doc:
            return []
        by_id = {p["id"]: p for p in doc.get("participants", [])}
        items: list[dict[str, Any]] = []
        for a in doc.get("assignments", []):
            giver = by_id.get(a["giver_id"])
            if giver:
                items.append(
                    {
                        "giver_id": giver["id"],
                        "giver_name": giver["name"],
                        "giver_phone": giver.get("phone", ""),
                        "reveal_token": a["reveal_token"],
                        "viewed_at": a.get("viewed_at"),
                    }
                )
        return sorted(items, key=lambda item: item["giver_id"])

    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                a.giver_id,
                p.name AS giver_name,
                p.phone AS giver_phone,
                a.reveal_token,
                a.viewed_at
            FROM assignments a
            JOIN participants p ON p.id = a.giver_id
            WHERE a.group_id = ?
            ORDER BY p.id ASC
            """,
            (group_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_reveal_by_token(reveal_token: str) -> dict[str, Any] | None:
    if use_firestore():
        snap = (
            get_firestore_client().collection("reveals").document(reveal_token).get()
        )
        if not snap.exists:
            return None
        rev = dict(snap.to_dict() or {})
        group = _fs_get_group_doc(rev["group_token"])
        if not group:
            return None
        by_id = {p["id"]: p for p in group.get("participants", [])}
        giver = by_id.get(rev["giver_id"])
        receiver = by_id.get(rev["receiver_id"])
        if not giver or not receiver:
            return None
        return {
            "reveal_token": reveal_token,
            "viewed_at": rev.get("viewed_at"),
            "group_name": group.get("name", ""),
            "event_date": group.get("event_date", ""),
            "location": group.get("location", ""),
            "budget": group.get("budget", ""),
            "draw_round": group.get("draw_round", 1),
            "giver_name": giver["name"],
            "receiver_name": receiver["name"],
            "receiver_wishlist": receiver.get("wishlist", ""),
        }

    with get_connection() as conn:
        row = conn.execute(
            """
            SELECT
                a.reveal_token,
                a.viewed_at,
                g.name AS group_name,
                g.event_date,
                g.location,
                g.budget,
                g.draw_round,
                giver.name AS giver_name,
                receiver.name AS receiver_name,
                receiver.wishlist AS receiver_wishlist
            FROM assignments a
            JOIN groups g ON g.id = a.group_id
            JOIN participants giver ON giver.id = a.giver_id
            JOIN participants receiver ON receiver.id = a.receiver_id
            WHERE a.reveal_token = ?
            """,
            (reveal_token,),
        ).fetchone()
    return dict(row) if row else None


def mark_revealed(reveal_token: str) -> str | None:
    now = _utc_now()

    if use_firestore():
        rev_ref = get_firestore_client().collection("reveals").document(reveal_token)
        snap = rev_ref.get()
        if not snap.exists:
            return None
        rev = dict(snap.to_dict() or {})
        if rev.get("viewed_at"):
            return rev["viewed_at"]
        rev_ref.update({"viewed_at": now})

        group = _fs_get_group_doc(rev["group_token"])
        if group:
            assignments = list(group.get("assignments", []))
            for a in assignments:
                if a.get("reveal_token") == reveal_token:
                    a["viewed_at"] = now
                    break
            _fs_group_ref(rev["group_token"]).update({"assignments": assignments})
        return now

    with get_connection() as conn:
        row = conn.execute(
            "SELECT viewed_at FROM assignments WHERE reveal_token = ?",
            (reveal_token,),
        ).fetchone()
        if not row:
            return None
        if row["viewed_at"]:
            return row["viewed_at"]
        conn.execute(
            "UPDATE assignments SET viewed_at = ? WHERE reveal_token = ?",
            (now, reveal_token),
        )
    return now
