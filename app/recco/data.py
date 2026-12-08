"""Use case 11: the administrator loads data.

  GET   /admin/data            what is loaded: table counts, MovieLens status, poster coverage
  POST  /admin/data/import     import uploaded MovieLens CSVs (movies.csv, links.csv, ratings.csv),
                               or, with no files, the CSVs in data/ (downloaded if missing)
  POST  /admin/data/posters    fill poster links from TMDB for up to N movies without one

The import runs the same script as the `loader` service (db/import/movielens.sql,
recco/movielens.py): LOAD DATA LOCAL INFILE into TEMPORARY staging tables, then
INSERT ... SELECT into movies, genres, movie_genres, users and ratings, all in ONE
transaction, so a bad file imports nothing. MovieLens can be imported once per
database (its raters become users 1000 + N); a second import is refused.
Routes live on the admin blueprint (endpoint `admin.data`) and use @admin_required.
"""
import os
import tempfile
from pathlib import Path

import click
from flask import flash, redirect, render_template, request, url_for

from . import db, movielens, tmdb
from .admin import bp
from .auth import admin_required

POSTER_BATCH_DEFAULT = 100
POSTER_BATCH_MAX = 2000
# First line each uploaded CSV must start with (the MovieLens column names).
HEADERS = {
    "movies.csv": "movieId,title,genres",
    "links.csv": "movieId,imdbId,tmdbId",
    "ratings.csv": "userId,movieId,rating,timestamp",
}

STATUS_SQL = """
SELECT (SELECT COUNT(*) FROM movies)                                   AS movies,
       (SELECT COUNT(*) FROM genres)                                   AS genres,
       (SELECT COUNT(*) FROM movie_genres)                             AS movie_genres,
       (SELECT COUNT(*) FROM users)                                    AS users,
       (SELECT COUNT(*) FROM users WHERE email LIKE %(marker)s)         AS movielens_users,
       (SELECT COUNT(*) FROM ratings)                                  AS ratings,
       (SELECT COUNT(*) FROM movies WHERE poster_url IS NOT NULL)      AS with_poster,
       (SELECT COUNT(*) FROM movies
        WHERE poster_url IS NULL AND tmdb_id IS NOT NULL)              AS poster_todo
"""


def load_status():
    with db.get_db().cursor() as cur:
        cur.execute(STATUS_SQL, {"marker": movielens.MARKER})
        status = cur.fetchone()
    status["imported"] = status["movielens_users"] > 0
    status["tmdb_key"] = bool(os.environ.get("TMDB_API_KEY", "").strip())
    return status


def _save_uploads(files, folder):
    """Save the three uploaded CSVs under their MovieLens names. Returns an error or None."""
    for name, header in HEADERS.items():
        upload = files.get(name.split(".")[0])
        if upload is None or not upload.filename:
            return f"Choose all three files: {', '.join(HEADERS)}."
        path = Path(folder) / name                     # fixed name: the client's file name is never used
        upload.save(path)
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            first = f.readline().strip()
        if first != header:
            return f'{name} does not look like the MovieLens file (first line should be "{header}").'
    return None


def import_folder(ml_dir):
    """Run the MovieLens import from a folder of CSVs in one transaction. Returns a summary string."""
    conn = db.connect(local_infile=True)
    try:
        if movielens.already_imported(conn):
            raise click.ClickException("MovieLens is already imported in this database.")
        try:
            movielens.run_import(conn, Path(ml_dir))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return movielens._counts(conn)
    finally:
        conn.close()


@bp.route("/admin/data")
@admin_required
def data():
    return render_template("admin/data.html", status=load_status(), headers=HEADERS,
                           batch_default=POSTER_BATCH_DEFAULT, batch_max=POSTER_BATCH_MAX)


@bp.route("/admin/data/import", methods=["POST"])
@admin_required
def data_import():
    if movielens.already_imported(db.get_db()):
        flash("MovieLens is already imported in this database. Reset the database to import again.", "error")
        return redirect(url_for("admin.data"))
    uploaded = any(f.filename for f in request.files.values())
    try:
        if uploaded:
            with tempfile.TemporaryDirectory() as folder:
                error = _save_uploads(request.files, folder)
                if error:
                    flash(error, "error")
                    return redirect(url_for("admin.data"))
                summary = import_folder(folder)
        else:
            folder = movielens.find_or_download()
            if folder is None:
                flash("No MovieLens CSVs in data/ and the download failed. Upload the files instead.", "error")
                return redirect(url_for("admin.data"))
            summary = import_folder(folder)
    except click.ClickException as exc:
        flash(f"Import failed, nothing was imported: {exc.format_message()}", "error")
        return redirect(url_for("admin.data"))
    flash(f"MovieLens imported. Now: {summary}.", "success")
    return redirect(url_for("admin.data"))


@bp.route("/admin/data/posters", methods=["POST"])
@admin_required
def data_posters():
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        flash("TMDB_API_KEY is not set in env/.env, so posters cannot be looked up.", "error")
        return redirect(url_for("admin.data"))
    raw = request.form.get("limit", "")
    limit = int(raw) if raw.isdigit() else POSTER_BATCH_DEFAULT
    limit = min(max(limit, 1), POSTER_BATCH_MAX)
    try:
        result = tmdb.fill_posters(db.get_db(), key, limit, echo=lambda _msg: None)
    except tmdb.InvalidKey as exc:
        flash(f"TMDB rejected the API key: {exc}", "error")
        return redirect(url_for("admin.data"))
    flash(f"Looked up {result['looked_up']} movies on TMDB: {result['found']} posters saved, "
          f"{result['no_poster']} without a poster.", "success")
    return redirect(url_for("admin.data"))
