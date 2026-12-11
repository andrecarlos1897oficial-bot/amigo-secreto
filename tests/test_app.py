"""Testes automatizados para o motor de sorteio e rotas Flask do Amigo Secreto."""

from __future__ import annotations

import random
import re
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import db
from app import create_app
from draw_engine import DrawError, run_draw


def test_draw_requires_at_least_three_participants():
    with pytest.raises(DrawError):
        run_draw([1, 2])


def test_draw_produces_valid_derangement():
    ids = [1, 2, 3, 4, 5, 6]
    result = run_draw(ids, rng=random.Random(42))

    assert set(result.keys()) == set(ids)
    assert set(result.values()) == set(ids)
    for giver, receiver in result.items():
        assert giver != receiver


def test_draw_respects_bidirectional_restrictions():
    # Dois casais: (1, 2) e (3, 4). Ninguém pode tirar o próprio par.
    ids = [1, 2, 3, 4]
    restrictions = [(1, 2), (3, 4)]

    for seed in range(25):
        result = run_draw(ids, restrictions, rng=random.Random(seed))
        assert set(result.keys()) == set(ids)
        assert set(result.values()) == set(ids)
        assert result[1] not in (1, 2)
        assert result[2] not in (1, 2)
        assert result[3] not in (3, 4)
        assert result[4] not in (3, 4)


def test_draw_impossible_restrictions_raises_error():
    # Com 3 pessoas, se 1 não pode tirar 2 nem 3, é impossível
    with pytest.raises(DrawError):
        run_draw([1, 2, 3], [(1, 2), (1, 3)])


def test_draw_large_group_with_many_restrictions():
    ids = list(range(1, 31))
    restrictions = [(i, i + 1) for i in range(1, 21, 2)]
    result = run_draw(ids, restrictions, rng=random.Random(7))

    assert set(result.keys()) == set(ids)
    assert set(result.values()) == set(ids)
    for a, b in restrictions:
        assert result[a] != b
        assert result[b] != a


def test_redraw_avoids_repeating_previous_assignment():
    ids = [1, 2, 3, 4, 5]
    first = run_draw(ids, rng=random.Random(10))
    second = run_draw(ids, previous_assignment=first, rng=random.Random(11))
    assert second != first


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_amigo_secreto.db"
    monkeypatch.setenv("AMIGO_SECRETO_DB", str(db_file))
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def test_full_group_draw_reveal_and_redraw_flow(client):
    # 1. Criar grupo
    res = client.post(
        "/grupos",
        data={
            "name": "Natal 2026",
            "budget": "Até R$ 100",
            "event_date": "24/12",
            "location": "Casa da Ana",
        },
        follow_redirects=False,
    )
    assert res.status_code == 302
    match = re.search(r"/grupo/([^/]+)$", res.headers["Location"])
    assert match is not None
    admin_token = match.group(1)

    # 2. Adicionar 4 participantes com dicas de presente
    people = [
        ("Ana", "Livros de suspense"),
        ("Bruno", "Café especial"),
        ("Carla", "Caneca térmica"),
        ("Diego", "Vinil de jazz"),
    ]
    for name, wishlist in people:
        r = client.post(
            f"/grupo/{admin_token}/participantes",
            data={"name": name, "wishlist": wishlist},
            follow_redirects=True,
        )
        assert r.status_code == 200
        assert name.encode("utf-8") in r.data

    group = db.get_group_by_token(admin_token)
    assert group is not None
    participants = db.list_participants(group["id"])
    assert len(participants) == 4

    # 3. Adicionar restrição (Ana <-> Bruno)
    r = client.post(
        f"/grupo/{admin_token}/restricoes",
        data={
            "participant_a_id": str(participants[0]["id"]),
            "participant_b_id": str(participants[1]["id"]),
        },
        follow_redirects=True,
    )
    assert r.status_code == 200
    assert len(db.list_restrictions(group["id"])) == 1

    # 4. Realizar sorteio
    r = client.post(f"/grupo/{admin_token}/sortear", follow_redirects=True)
    assert r.status_code == 200
    assert b"Links secretos individuais" in r.data

    assignments = db.get_assignments_summary(group["id"])
    assert len(assignments) == 4

    # 5. Testar revelação individual sem vazar antes do POST
    first_token = assignments[0]["reveal_token"]
    reveal_html = client.get(f"/revelar/{first_token}")
    assert reveal_html.status_code == 200
    assert b"Abrir meu sorteio" in reveal_html.data

    reveal_api = client.post(f"/api/revelar/{first_token}")
    assert reveal_api.status_code == 200
    payload = reveal_api.get_json()
    assert payload["giver_name"] == "Ana"
    assert payload["receiver_name"] in ("Carla", "Diego")
    assert payload["receiver_wishlist"] != ""
    assert payload["viewed_at"] is not None

    # 6. Testar modo presencial
    presencial = client.get(f"/grupo/{admin_token}/presencial")
    assert presencial.status_code == 200
    assert b"Modo presencial" in presencial.data
    assert b"1 de 4" in presencial.data

    # 7. Refazer sorteio mantendo participantes e restrições
    r = client.post(f"/grupo/{admin_token}/sortear", follow_redirects=True)
    assert r.status_code == 200
    updated_group = db.get_group_by_token(admin_token)
    assert updated_group["draw_round"] == 2
    assert len(db.list_participants(group["id"])) == 4
    assert len(db.list_restrictions(group["id"])) == 1

    # Token antigo não funciona mais
    old_link = client.get(f"/revelar/{first_token}")
    assert old_link.status_code == 404


class _FakeSnap:
    def __init__(self, doc_id: str, data: dict | None):
        self.id = doc_id
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _FakeDocRef:
    def __init__(self, store: dict, doc_id: str):
        self._store = store
        self._id = doc_id

    def get(self):
        return _FakeSnap(self._id, self._store.get(self._id))

    def set(self, data: dict):
        self._store[self._id] = dict(data)

    def update(self, data: dict):
        current = dict(self._store[self._id])
        current.update(data)
        self._store[self._id] = current

    def delete(self):
        self._store.pop(self._id, None)


class _FakeCollection:
    def __init__(self, store: dict):
        self._store = store

    def document(self, doc_id: str):
        return _FakeDocRef(self._store, doc_id)

    def stream(self):
        return [_FakeSnap(k, v) for k, v in self._store.items()]


class _FakeFirestoreClient:
    def __init__(self):
        self._collections: dict[str, dict] = {}

    def collection(self, name: str):
        return _FakeCollection(self._collections.setdefault(name, {}))


def test_firestore_backend_full_flow(monkeypatch):
    fake_client = _FakeFirestoreClient()
    monkeypatch.delenv("AMIGO_SECRETO_DB", raising=False)
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", '{"type":"service_account"}')
    db.set_firestore_client(fake_client)

    try:
        app = create_app()
        app.config["TESTING"] = True
        with app.test_client() as fs_client:
            res = fs_client.post(
                "/grupos",
                data={"name": "Firma Cloud", "budget": "R$ 100", "event_date": "20/12"},
                follow_redirects=False,
            )
            assert res.status_code == 302
            admin_token = re.search(r"/grupo/([^/]+)$", res.headers["Location"]).group(1)

            for name, wish in [
                ("Ana", "Livro"),
                ("Bruno", "Café"),
                ("Carla", "Caneca"),
                ("Diego", "Vinil"),
            ]:
                r = fs_client.post(
                    f"/grupo/{admin_token}/participantes",
                    data={"name": name, "wishlist": wish},
                )
                assert r.status_code == 302

            participants = db.list_participants(admin_token)
            assert len(participants) == 4

            # Restrição Ana <-> Bruno
            fs_client.post(
                f"/grupo/{admin_token}/restricoes",
                data={
                    "participant_a_id": str(participants[0]["id"]),
                    "participant_b_id": str(participants[1]["id"]),
                },
            )
            assert len(db.list_restrictions(admin_token)) == 1

            # Sortear -> redireciona para /sorteio
            draw_res = fs_client.post(f"/grupo/{admin_token}/sortear", follow_redirects=True)
            assert draw_res.status_code == 200
            assert b"Links secretos individuais" in draw_res.data

            assignments = db.get_assignments_summary(admin_token)
            assert len(assignments) == 4
            token = assignments[0]["reveal_token"]

            rev = fs_client.post(f"/api/revelar/{token}")
            assert rev.status_code == 200
            payload = rev.get_json()
            assert payload["giver_name"] == "Ana"
            assert payload["receiver_name"] in ("Carla", "Diego")
            assert payload["viewed_at"] is not None

            # Refazer sorteio invalida o link anterior
            fs_client.post(f"/grupo/{admin_token}/sortear", follow_redirects=True)
            assert fs_client.get(f"/revelar/{token}").status_code == 404
    finally:
        db.set_firestore_client(None)


def test_group_privacy_between_sessions(tmp_path, monkeypatch):
    monkeypatch.setenv("AMIGO_SECRETO_DB", str(tmp_path / "privacy.db"))
    app = create_app()
    app.config["TESTING"] = True

    with app.test_client() as user_a, app.test_client() as user_b:
        user_a.post("/grupos", data={"name": "Grupo Privado A"})
        assert b"Grupo Privado A" in user_a.get("/").data
        assert b"Grupo Privado A" not in user_b.get("/").data


def test_security_headers_and_csrf_protection(tmp_path, monkeypatch):
    monkeypatch.setenv("AMIGO_SECRETO_DB", str(tmp_path / "sec.db"))
    app = create_app()
    app.config["TESTING"] = False

    with app.test_client() as sec_client:
        home = sec_client.get("/")
        assert home.status_code == 200
        assert home.headers["X-Content-Type-Options"] == "nosniff"
        assert home.headers["X-Frame-Options"] == "DENY"
        assert home.headers["Referrer-Policy"] == "no-referrer"

        # POST sem CSRF deve ser bloqueado com 403
        blocked = sec_client.post("/grupos", data={"name": "Sem Token"})
        assert blocked.status_code == 403

        # POST com CSRF válido da sessão funciona
        match = re.search(rb'name="csrf_token" value="([^"]+)"', home.data)
        assert match is not None
        csrf = match.group(1).decode("utf-8")
        ok = sec_client.post("/grupos", data={"name": "Com Token", "csrf_token": csrf})
        assert ok.status_code == 302




