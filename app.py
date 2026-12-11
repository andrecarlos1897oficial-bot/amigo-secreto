"""Aplicativo web Flask para sorteio de Amigo Secreto."""

from __future__ import annotations

import os
import secrets
from urllib.parse import quote

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import db
from draw_engine import DrawError, run_draw

MAX_PARTICIPANTS_PER_GROUP = 100


def _clean_text(value: str, max_len: int) -> str:
    return (value or "").strip()[:max_len]


def _get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(24)
        session["_csrf_token"] = token
    return token


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY", "amigo-secreto-local-dev-key")
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("VERCEL"))
    db.init_db()

    @app.context_processor
    def inject_security_helpers():
        return {"csrf_token": _get_csrf_token}

    @app.before_request
    def verify_csrf():
        if request.method != "POST":
            return None
        if app.config.get("TESTING"):
            return None
        if request.path.startswith("/api/revelar/"):
            return None
        expected = session.get("_csrf_token")
        provided = request.form.get("csrf_token", "")
        if not expected or not provided or not secrets.compare_digest(expected, provided):
            abort(403)
        return None

    @app.after_request
    def apply_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.path.startswith("/revelar/") or request.path.startswith("/api/revelar/"):
            response.headers["Cache-Control"] = "no-store, max-age=0"
        return response

    @app.route("/")
    def index():
        owned_tokens = session.get("owned_tokens", [])
        recent_groups = db.list_groups_by_tokens(owned_tokens)
        return render_template("index.html", recent_groups=recent_groups)

    @app.route("/grupos", methods=["POST"])
    def create_group():
        name = _clean_text(request.form.get("name", ""), 80)
        event_date = _clean_text(request.form.get("event_date", ""), 40)
        location = _clean_text(request.form.get("location", ""), 100)
        budget = _clean_text(request.form.get("budget", ""), 40)

        if not name:
            flash("Informe um nome para o grupo.", "error")
            return redirect(url_for("index"))

        group = db.create_group(
            name=name,
            event_date=event_date,
            location=location,
            budget=budget,
        )
        owned = [t for t in session.get("owned_tokens", []) if t != group["admin_token"]]
        session["owned_tokens"] = [group["admin_token"], *owned][:12]
        flash("Grupo criado. Agora adicione os participantes.", "success")
        return redirect(url_for("group_dashboard", admin_token=group["admin_token"]))

    def _enrich_assignments(group: dict, assignments: list[dict]) -> list[dict]:
        for item in assignments:
            reveal_url = url_for(
                "reveal_page", reveal_token=item["reveal_token"], _external=True
            )
            item["reveal_url"] = reveal_url
            wa_text = (
                f"Oi, {item['giver_name']}. "
                f"Aqui está o seu link secreto para o amigo secreto "
                f"\"{group['name']}\": {reveal_url}"
            )
            item["whatsapp_url"] = f"https://wa.me/?text={quote(wa_text)}"
        return assignments

    @app.route("/grupo/<admin_token>")
    def group_dashboard(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        participants = db.list_participants(group["id"])
        restrictions = db.list_restrictions(group["id"])
        assignments = db.get_assignments_summary(group["id"])
        viewed_count = sum(1 for item in assignments if item["viewed_at"])

        return render_template(
            "group.html",
            group=group,
            participants=participants,
            restrictions=restrictions,
            assignments=assignments,
            viewed_count=viewed_count,
        )

    @app.route("/grupo/<admin_token>/sorteio")
    def draw_results(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        assignments = _enrich_assignments(
            group, db.get_assignments_summary(group["id"])
        )
        if not assignments:
            flash("Realize o sorteio primeiro para ver os links individuais.", "info")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        viewed_count = sum(1 for item in assignments if item["viewed_at"])
        return render_template(
            "draw_ready.html",
            group=group,
            assignments=assignments,
            viewed_count=viewed_count,
        )

    @app.route("/grupo/<admin_token>/editar", methods=["POST"])
    def edit_group(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        name = _clean_text(request.form.get("name", ""), 80)
        if not name:
            flash("O nome do grupo não pode ficar vazio.", "error")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        db.update_group(
            group_id=group["id"],
            name=name,
            event_date=_clean_text(request.form.get("event_date", ""), 40),
            location=_clean_text(request.form.get("location", ""), 100),
            budget=_clean_text(request.form.get("budget", ""), 40),
        )
        flash("Detalhes do grupo atualizados.", "success")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route("/grupo/<admin_token>/excluir", methods=["POST"])
    def delete_group(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        db.delete_group(group["id"])
        session["owned_tokens"] = [
            t for t in session.get("owned_tokens", []) if t != admin_token
        ]
        flash("Grupo excluído.", "success")
        return redirect(url_for("index"))

    @app.route("/grupo/<admin_token>/participantes", methods=["POST"])
    def add_participant(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        name = _clean_text(request.form.get("name", ""), 60)
        wishlist = _clean_text(request.form.get("wishlist", ""), 240)
        if not name:
            flash("Informe o nome do participante.", "error")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        if len(db.list_participants(group["id"])) >= MAX_PARTICIPANTS_PER_GROUP:
            flash(
                f"Limite de {MAX_PARTICIPANTS_PER_GROUP} participantes por grupo atingido.",
                "error",
            )
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        had_draw = bool(group["drawn_at"])
        db.add_participant(group["id"], name=name, wishlist=wishlist)
        if had_draw:
            flash(
                f"{name} foi adicionado. Como o grupo mudou, faça o sorteio novamente.",
                "info",
            )
        else:
            flash(f"{name} entrou no grupo.", "success")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route(
        "/grupo/<admin_token>/participantes/<int:participant_id>/editar",
        methods=["POST"],
    )
    def edit_participant(admin_token: str, participant_id: int):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        name = _clean_text(request.form.get("name", ""), 60)
        wishlist = _clean_text(request.form.get("wishlist", ""), 240)
        if not name:
            flash("O nome do participante não pode ficar vazio.", "error")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        if db.update_participant(group["id"], participant_id, name=name, wishlist=wishlist):
            flash("Participante atualizado.", "success")
        else:
            flash("Participante não encontrado.", "error")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route(
        "/grupo/<admin_token>/participantes/<int:participant_id>/remover",
        methods=["POST"],
    )
    def remove_participant(admin_token: str, participant_id: int):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        had_draw = bool(group["drawn_at"])
        if db.remove_participant(group["id"], participant_id):
            if had_draw:
                flash(
                    "Participante removido. Faça um novo sorteio para atualizar os pares.",
                    "info",
                )
            else:
                flash("Participante removido.", "success")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route("/grupo/<admin_token>/restricoes", methods=["POST"])
    def add_restriction(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        try:
            a_id = int(request.form.get("participant_a_id", "0"))
            b_id = int(request.form.get("participant_b_id", "0"))
        except ValueError:
            flash("Selecione dois participantes válidos.", "error")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        ok, message = db.add_restriction(group["id"], a_id, b_id)
        flash(message, "success" if ok else "error")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route(
        "/grupo/<admin_token>/restricoes/<int:restriction_id>/remover",
        methods=["POST"],
    )
    def remove_restriction(admin_token: str, restriction_id: int):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        if db.remove_restriction(group["id"], restriction_id):
            flash("Restrição removida.", "success")
        return redirect(url_for("group_dashboard", admin_token=admin_token))

    @app.route("/grupo/<admin_token>/sortear", methods=["POST"])
    def perform_draw(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        participants = db.list_participants(group["id"])
        restrictions = db.list_restrictions(group["id"])
        previous = db.get_current_mapping(group["id"]) or None

        participant_ids = [p["id"] for p in participants]
        restricted_pairs = [
            (r["participant_a_id"], r["participant_b_id"]) for r in restrictions
        ]

        try:
            mapping = run_draw(
                participant_ids,
                restricted_pairs,
                previous_assignment=previous,
            )
        except DrawError as exc:
            flash(str(exc), "error")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        draw_round = db.save_assignments(group["id"], mapping)
        if draw_round > 1:
            flash(
                f"Novo sorteio realizado (rodada {draw_round}). Os links anteriores foram substituídos.",
                "success",
            )
        else:
            flash(
                "Sorteio realizado. Envie os links secretos ou use o modo presencial.",
                "success",
            )
        return redirect(url_for("draw_results", admin_token=admin_token))

    @app.route("/grupo/<admin_token>/presencial")
    def presencial_mode(admin_token: str):
        group = db.get_group_by_token(admin_token)
        if not group:
            abort(404)

        assignments = db.get_assignments_summary(group["id"])
        if not assignments:
            flash("Realize o sorteio antes de abrir o modo presencial.", "info")
            return redirect(url_for("group_dashboard", admin_token=admin_token))

        viewed_count = sum(1 for item in assignments if item["viewed_at"])
        return render_template(
            "presencial.html",
            group=group,
            assignments=assignments,
            viewed_count=viewed_count,
        )

    @app.route("/revelar/<reveal_token>")
    def reveal_page(reveal_token: str):
        data = db.get_reveal_by_token(reveal_token)
        if not data:
            return render_template("reveal_invalid.html"), 404
        return render_template("reveal.html", reveal=data)

    @app.route("/api/revelar/<reveal_token>", methods=["POST"])
    def api_reveal(reveal_token: str):
        data = db.get_reveal_by_token(reveal_token)
        if not data:
            return jsonify({"error": "Link inválido ou expirado."}), 404

        viewed_at = db.mark_revealed(reveal_token)
        return jsonify(
            {
                "giver_name": data["giver_name"],
                "receiver_name": data["receiver_name"],
                "receiver_wishlist": data["receiver_wishlist"],
                "group_name": data["group_name"],
                "event_date": data["event_date"],
                "location": data["location"],
                "budget": data["budget"],
                "viewed_at": viewed_at,
            }
        )

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    app.run(host="127.0.0.1", port=port, debug=False)
