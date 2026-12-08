import os

import click
from flask import Flask, render_template
from werkzeug.security import generate_password_hash
from . import (admin, auth, browse, catalog, data, db, lists, movielens, movies, pages, recommend,
               search, tmdb, watch)


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", "dev")
    app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024   # admin CSV upload (ratings.csv is ~2.5 MB)
    db.init_app(app)
    app.cli.add_command(movielens.import_movielens_command)
    app.cli.add_command(tmdb.fetch_posters_command)
    app.register_blueprint(auth.bp)
    app.register_blueprint(pages.bp)

    @app.context_processor
    def inject_current_user():
        return {"current_user": auth.load_current_user()}

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template("403.html"), 403

    app.register_blueprint(movies.bp)
    app.register_blueprint(browse.bp)
    app.register_blueprint(search.bp)
    app.register_blueprint(watch.bp)
    app.register_blueprint(lists.bp)
    app.register_blueprint(recommend.bp)
    app.register_blueprint(admin.bp)     # also carries the catalogue and data routes (catalog.py, data.py)
    app.jinja_env.globals["admin_sections"] = admin.SECTIONS      # admin sub-menu
    app.jinja_env.globals["my_list_ids"] = lists.my_list_ids   # used by the movie_row macro

    @app.route("/")
    def index():
        """Public landing page: Netflix-style movie rows (see recco/browse.py)."""
        user = auth.load_current_user()
        return render_template("index.html", collections=browse.load_collections(user),
                               continue_row=browse.load_continue_watching(user),
                               recommendation_rows=recommend.load_rows(user),
                               trending_row=browse.load_trending(user))

    @app.route("/top-rated")
    def top_rated():
        """Use case 9: the top-rated movies of every genre, one row per genre."""
        return render_template("top_rated.html",
                               rows=browse.load_top_rated_by_genre(auth.load_current_user()),
                               min_ratings=browse.TOP_RATED_MIN_RATINGS)

    @app.route("/health")
    def health():
        """DB 연결 및 테이블 목록 확인용 (환경 구축 검증)."""
        with db.get_db().cursor() as cur:
            cur.execute("SELECT VERSION() AS v, @@session.time_zone AS tz")
            info = cur.fetchone()
            cur.execute(
                "SELECT table_name AS t FROM information_schema.tables "
                "WHERE table_schema = DATABASE() ORDER BY table_name"
            )
            tables = [r["t"] for r in cur.fetchall()]
        return {"mysql_version": info["v"], "time_zone": info["tz"],
                "table_count": len(tables), "tables": tables}

    @app.cli.command("ensure-admin")
    def ensure_admin():
        """관리자가 하나도 없으면 ADMIN_* 환경변수로 생성 (컨테이너 시작 시 자동 실행)."""
        conn = db.get_db()
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM users WHERE role = 'admin'")
            if cur.fetchone()["n"] > 0:
                click.echo("admin already exists, skipping")
                return
            username = os.environ.get("ADMIN_USERNAME", "admin")
            cur.execute(
                "INSERT INTO users (username, email, password_hash, role) "
                "VALUES (%s, %s, %s, 'admin')",
                (username,
                 os.environ.get("ADMIN_EMAIL", "admin@recco.local"),
                 generate_password_hash(os.environ.get("ADMIN_PASSWORD", "admin1234"))),
            )
        conn.commit()
        click.echo(f"admin '{username}' created")

    return app
