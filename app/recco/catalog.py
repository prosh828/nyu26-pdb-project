"""Use case 10: the administrator manages the catalogue (movies and genre tags).

  GET        /admin/catalog                    search the movies (?q=title&page=n), list the genres
  GET/POST   /admin/catalog/new                add a movie with its genre tags
  GET/POST   /admin/catalog/<id>/edit          edit a movie and replace its genre tags
  GET/POST   /admin/catalog/<id>/delete        confirm, then delete a movie
  POST       /admin/catalog/genres             add a genre
  POST       /admin/catalog/genres/<id>/rename rename a genre
  POST       /admin/catalog/genres/<id>/delete delete an unused genre

The routes live on the admin blueprint, so the admin sub-menu keeps the
endpoint `admin.catalog`. Every route uses @admin_required, and every write
also repeats the role check inside the SQL (Part 2 query 10): the statement
changes nothing unless the signed-in user is still an admin in the users
table. A movie and its genre tags are written in one transaction.

What the database enforces (db/init/01_schema.sql), reported back as form errors:
- UNIQUE (title, release_year) and UNIQUE (tmdb_id)                -> error 1062
- release_year 1870-2100, runtime > 0                               -> also checked here
- deleting a movie cascades to its genre tags, ratings, view events,
  watchlist / hidden entries and recommendations
- movie_genres -> genres is ON DELETE RESTRICT: a genre still used
  by a movie cannot be deleted                                       -> error 1451
"""
import pymysql
from flask import abort, flash, redirect, render_template, request, url_for

from . import db
from .admin import bp
from .auth import admin_required, load_current_user

PAGE_SIZE = 25
TITLE_MAX = 255           # movies.title VARCHAR(255)
POSTER_MAX = 500          # movies.poster_url VARCHAR(500)
GENRE_MAX = 50            # genres.name VARCHAR(50)
YEAR_MIN, YEAR_MAX = 1870, 2100
RUNTIME_MAX = 32767       # SMALLINT
LIKE_ESCAPE = "!"

# Only an admin (checked again inside each statement) can change the catalogue.
IS_ADMIN = "EXISTS (SELECT 1 FROM users WHERE user_id = %(actor_id)s AND role = 'admin')"

LIST_SQL = """
SELECT m.movie_id, m.title, m.release_year, m.runtime, m.tmdb_id, m.poster_url,
       (SELECT GROUP_CONCAT(g.name ORDER BY g.name SEPARATOR ', ')
        FROM movie_genres mg JOIN genres g ON g.genre_id = mg.genre_id
        WHERE mg.movie_id = m.movie_id)                              AS genres,
       (SELECT COUNT(*) FROM ratings r WHERE r.movie_id = m.movie_id) AS rating_count
FROM movies m
WHERE %(pattern)s IS NULL OR m.title LIKE %(pattern)s ESCAPE '!'
ORDER BY m.title, m.release_year, m.movie_id
LIMIT %(limit)s OFFSET %(offset)s
"""
COUNT_SQL = """
SELECT COUNT(*) AS n FROM movies m
WHERE %(pattern)s IS NULL OR m.title LIKE %(pattern)s ESCAPE '!'
"""
GENRES_SQL = """
SELECT g.genre_id, g.name, COUNT(mg.movie_id) AS movie_count
FROM genres g LEFT JOIN movie_genres mg ON mg.genre_id = g.genre_id
GROUP BY g.genre_id, g.name
ORDER BY g.name
"""
MOVIE_SQL = """
SELECT movie_id, title, release_year, runtime, tmdb_id, poster_url FROM movies WHERE movie_id = %(movie_id)s
"""
MOVIE_GENRE_IDS_SQL = "SELECT genre_id FROM movie_genres WHERE movie_id = %(movie_id)s"
# What a delete takes with it (shown on the confirmation page).
DEPENDENTS_SQL = """
SELECT (SELECT COUNT(*) FROM ratings         WHERE movie_id = %(movie_id)s) AS ratings,
       (SELECT COUNT(*) FROM view_events     WHERE movie_id = %(movie_id)s) AS view_events,
       (SELECT COUNT(*) FROM watchlist       WHERE movie_id = %(movie_id)s) AS watchlist,
       (SELECT COUNT(*) FROM hidden_movies   WHERE movie_id = %(movie_id)s) AS hidden,
       (SELECT COUNT(*) FROM recommendations
        WHERE movie_id = %(movie_id)s OR seed_movie_id = %(movie_id)s)       AS recommendations
"""

# Part 2 query (10): the INSERT inserts nothing unless the actor is an admin.
INSERT_MOVIE_SQL = """
INSERT INTO movies (title, release_year, runtime, tmdb_id, poster_url)
SELECT %(title)s, %(release_year)s, %(runtime)s, %(tmdb_id)s, %(poster_url)s
FROM   DUAL
WHERE  """ + IS_ADMIN
UPDATE_MOVIE_SQL = """
UPDATE movies
SET    title = %(title)s, release_year = %(release_year)s, runtime = %(runtime)s,
       tmdb_id = %(tmdb_id)s, poster_url = %(poster_url)s
WHERE  movie_id = %(movie_id)s
  AND  """ + IS_ADMIN
DELETE_TAGS_SQL = """
DELETE FROM movie_genres WHERE movie_id = %(movie_id)s AND """ + IS_ADMIN
INSERT_TAGS_SQL = """
INSERT INTO movie_genres (movie_id, genre_id)
SELECT %(movie_id)s, g.genre_id FROM genres g
WHERE  g.genre_id IN %(genre_ids)s AND """ + IS_ADMIN
DELETE_MOVIE_SQL = """
DELETE FROM movies WHERE movie_id = %(movie_id)s AND """ + IS_ADMIN

INSERT_GENRE_SQL = """
INSERT INTO genres (name) SELECT %(name)s FROM DUAL WHERE """ + IS_ADMIN
RENAME_GENRE_SQL = """
UPDATE genres SET name = %(name)s WHERE genre_id = %(genre_id)s AND """ + IS_ADMIN
DELETE_GENRE_SQL = """
DELETE FROM genres WHERE genre_id = %(genre_id)s AND """ + IS_ADMIN

# MySQL error numbers turned into messages for the form.
DUPLICATE_KEY, ROW_IS_REFERENCED, CHECK_VIOLATED = 1062, 1451, 3819


# --- validation ------------------------------------------------------------------
def _optional_int(form, field, label, lo, hi, errors):
    raw = (form.get(field) or "").strip()
    if not raw:
        return None
    if not raw.isdigit() or not lo <= int(raw) <= hi:
        errors.append(f"{label} must be a whole number from {lo} to {hi}.")
        return None
    return int(raw)


def parse_movie_form(form, valid_genre_ids):
    """(values, genre_ids, errors) from a submitted movie form."""
    errors = []
    title = " ".join((form.get("title") or "").split())
    if not title:
        errors.append("Title is required.")
    elif len(title) > TITLE_MAX:
        errors.append(f"Title can be at most {TITLE_MAX} characters.")
    release_year = _optional_int(form, "release_year", "Release year", YEAR_MIN, YEAR_MAX, errors)
    runtime = _optional_int(form, "runtime", "Runtime", 1, RUNTIME_MAX, errors)
    tmdb_id = _optional_int(form, "tmdb_id", "TMDB id", 1, 2**31 - 1, errors)
    poster_url = (form.get("poster_url") or "").strip() or None
    if poster_url is not None:
        if not poster_url.startswith(("https://", "http://")):
            errors.append("Poster link must start with https:// or http://.")
        elif len(poster_url) > POSTER_MAX:
            errors.append(f"Poster link can be at most {POSTER_MAX} characters.")
    genre_ids = set()
    for raw in form.getlist("genre_ids"):
        if not raw.isdigit() or int(raw) not in valid_genre_ids:
            errors.append("Pick genres from the list.")
            break
        genre_ids.add(int(raw))
    values = {"title": title, "release_year": release_year, "runtime": runtime,
              "tmdb_id": tmdb_id, "poster_url": poster_url}
    return values, sorted(genre_ids), errors


def parse_genre_name(form):
    """(name, error) for the genre forms."""
    name = " ".join((form.get("name") or "").split())
    if not name:
        return None, "Genre name is required."
    if len(name) > GENRE_MAX:
        return None, f"Genre name can be at most {GENRE_MAX} characters."
    return name, None


def _movie_db_error(exc):
    code = exc.args[0] if exc.args else None
    if code == DUPLICATE_KEY:
        if "tmdb" in str(exc.args[1]):
            return "Another movie already has this TMDB id."
        return "A movie with this title and release year already exists."
    if code == CHECK_VIOLATED:
        return "The release year or runtime is out of range."
    raise exc


# --- helpers ----------------------------------------------------------------------
def _like(text):
    escaped = (text.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
                   .replace("%", LIKE_ESCAPE + "%").replace("_", LIKE_ESCAPE + "_"))
    return "%" + escaped + "%"


def _genres(cur):
    cur.execute(GENRES_SQL)
    return cur.fetchall()


def _actor():
    return load_current_user()["user_id"]


def _form_page(template_values, status=200):
    return render_template("admin/catalog_form.html", **template_values), status


def _write_movie(conn, values, genre_ids, movie_id=None):
    """Insert or update a movie and replace its genre tags, in one transaction.

    Returns the movie id, or None when the role check inside the SQL refused the change."""
    params = dict(values, actor_id=_actor())
    with conn.cursor() as cur:
        if movie_id is None:
            if cur.execute(INSERT_MOVIE_SQL, params) != 1:
                conn.rollback()
                return None
            movie_id = cur.lastrowid
        else:
            cur.execute("SELECT " + IS_ADMIN + " AS ok", params)
            if not cur.fetchone()["ok"]:
                conn.rollback()
                return None
            params["movie_id"] = movie_id
            cur.execute(UPDATE_MOVIE_SQL, params)        # 0 rows when nothing changed: not an error
            cur.execute(DELETE_TAGS_SQL, {"movie_id": movie_id, "actor_id": params["actor_id"]})
        if genre_ids:
            cur.execute(INSERT_TAGS_SQL, {"movie_id": movie_id, "genre_ids": tuple(genre_ids),
                                          "actor_id": params["actor_id"]})
    conn.commit()
    return movie_id


# --- movies -----------------------------------------------------------------------
@bp.route("/admin/catalog")
@admin_required
def catalog():
    q = " ".join(request.args.get("q", "").split())[:TITLE_MAX]
    page = request.args.get("page", "1")
    page = int(page) if page.isdigit() and int(page) > 0 else 1
    params = {"pattern": _like(q) if q else None, "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}
    with db.get_db().cursor() as cur:
        cur.execute(COUNT_SQL, params)
        total = cur.fetchone()["n"]
        cur.execute(LIST_SQL, params)
        movies = cur.fetchall()
        genres = _genres(cur)
    pages = max(1, -(-total // PAGE_SIZE))
    return render_template("admin/catalog.html", movies=movies, genres=genres, q=q, page=min(page, pages),
                           pages=pages, total=total, genre_max=GENRE_MAX)


@bp.route("/admin/catalog/new", methods=["GET", "POST"])
@admin_required
def catalog_new():
    conn = db.get_db()
    with conn.cursor() as cur:
        genres = _genres(cur)
    page = {"mode": "new", "movie": {}, "selected": set(), "genres": genres, "errors": [],
            "year_min": YEAR_MIN, "year_max": YEAR_MAX}
    if request.method == "GET":
        return _form_page(page)
    values, genre_ids, errors = parse_movie_form(request.form, {g["genre_id"] for g in genres})
    page.update(movie=values, selected=set(genre_ids), errors=errors)
    if errors:
        return _form_page(page, 400)
    try:
        movie_id = _write_movie(conn, values, genre_ids)
    except pymysql.err.IntegrityError as exc:
        conn.rollback()
        page["errors"] = [_movie_db_error(exc)]
        return _form_page(page, 400)
    if movie_id is None:
        abort(403)
    flash(f'Added "{values["title"]}".', "success")
    return redirect(url_for("admin.catalog_edit", movie_id=movie_id))


@bp.route("/admin/catalog/<int:movie_id>/edit", methods=["GET", "POST"])
@admin_required
def catalog_edit(movie_id):
    conn = db.get_db()
    with conn.cursor() as cur:
        cur.execute(MOVIE_SQL, {"movie_id": movie_id})
        movie = cur.fetchone()
        if movie is None:
            abort(404)
        cur.execute(MOVIE_GENRE_IDS_SQL, {"movie_id": movie_id})
        selected = {r["genre_id"] for r in cur.fetchall()}
        genres = _genres(cur)
    page = {"mode": "edit", "movie_id": movie_id, "movie": movie, "selected": selected, "genres": genres,
            "errors": [], "year_min": YEAR_MIN, "year_max": YEAR_MAX}
    if request.method == "GET":
        return _form_page(page)
    values, genre_ids, errors = parse_movie_form(request.form, {g["genre_id"] for g in genres})
    page.update(movie=values, selected=set(genre_ids), errors=errors)
    if errors:
        return _form_page(page, 400)
    try:
        if _write_movie(conn, values, genre_ids, movie_id) is None:
            abort(403)
    except pymysql.err.IntegrityError as exc:
        conn.rollback()
        page["errors"] = [_movie_db_error(exc)]
        return _form_page(page, 400)
    flash(f'Saved "{values["title"]}".', "success")
    return redirect(url_for("admin.catalog_edit", movie_id=movie_id))


@bp.route("/admin/catalog/<int:movie_id>/delete", methods=["GET", "POST"])
@admin_required
def catalog_delete(movie_id):
    conn = db.get_db()
    with conn.cursor() as cur:
        cur.execute(MOVIE_SQL, {"movie_id": movie_id})
        movie = cur.fetchone()
        if movie is None:
            abort(404)
        if request.method == "GET":
            cur.execute(DEPENDENTS_SQL, {"movie_id": movie_id})
            return render_template("admin/catalog_delete.html", movie=movie, dependents=cur.fetchone())
        deleted = cur.execute(DELETE_MOVIE_SQL, {"movie_id": movie_id, "actor_id": _actor()})
    conn.commit()
    if deleted != 1:
        abort(403)
    flash(f'Deleted "{movie["title"]}" and everything that referred to it.', "success")
    return redirect(url_for("admin.catalog"))


# --- genres -----------------------------------------------------------------------
def _genre_write(sql, params, done_message):
    conn = db.get_db()
    try:
        with conn.cursor() as cur:
            changed = cur.execute(sql, dict(params, actor_id=_actor()))
        conn.commit()
    except pymysql.err.IntegrityError as exc:
        conn.rollback()
        code = exc.args[0] if exc.args else None
        if code == DUPLICATE_KEY:
            flash(f'A genre named "{params.get("name")}" already exists.', "error")
        elif code == ROW_IS_REFERENCED:
            flash("This genre is still used by movies. Remove it from those movies first.", "error")
        else:
            raise
        return redirect(url_for("admin.catalog") + "#genres")
    if changed:
        flash(done_message, "success")
    else:
        flash("Nothing was changed.", "error")
    return redirect(url_for("admin.catalog") + "#genres")


@bp.route("/admin/catalog/genres", methods=["POST"])
@admin_required
def genre_add():
    name, error = parse_genre_name(request.form)
    if error:
        flash(error, "error")
        return redirect(url_for("admin.catalog") + "#genres")
    return _genre_write(INSERT_GENRE_SQL, {"name": name}, f'Added genre "{name}".')


@bp.route("/admin/catalog/genres/<int:genre_id>/rename", methods=["POST"])
@admin_required
def genre_rename(genre_id):
    name, error = parse_genre_name(request.form)
    if error:
        flash(error, "error")
        return redirect(url_for("admin.catalog") + "#genres")
    return _genre_write(RENAME_GENRE_SQL, {"name": name, "genre_id": genre_id}, f'Renamed the genre to "{name}".')


@bp.route("/admin/catalog/genres/<int:genre_id>/delete", methods=["POST"])
@admin_required
def genre_delete(genre_id):
    return _genre_write(DELETE_GENRE_SQL, {"genre_id": genre_id}, "Deleted the genre.")
