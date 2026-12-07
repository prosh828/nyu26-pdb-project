"""Tests for use case 10: catalogue management (recco/catalog.py).

Integration tests against the isolated `recco_test` database only (see
tests/support.py). Run (inside the app container):
    python -m unittest discover -s tests -t . -v
"""
import unittest

from recco import catalog
from tests import support
from tests.test_watch import WatchTestCase


class ParseMovieFormTest(unittest.TestCase):
    class Form(dict):
        def getlist(self, key):
            value = self.get(key, [])
            return value if isinstance(value, list) else [value]

    def parse(self, **fields):
        return catalog.parse_movie_form(self.Form(fields), {1, 2, 3})

    def test_valid_form_is_normalised(self):
        values, genres, errors = self.parse(title="  The   New  Movie ", release_year="1999", runtime="",
                                            tmdb_id="603", poster_url=" https://x.org/p.jpg ",
                                            genre_ids=["3", "1", "3"])
        self.assertEqual(errors, [])
        self.assertEqual(values, {"title": "The New Movie", "release_year": 1999, "runtime": None,
                                  "tmdb_id": 603, "poster_url": "https://x.org/p.jpg"})
        self.assertEqual(genres, [1, 3])

    def test_invalid_values_are_reported(self):
        for fields in ({"title": " "}, {"title": "x" * 256}, {"title": "A", "release_year": "1800"},
                       {"title": "A", "release_year": "abc"}, {"title": "A", "runtime": "0"},
                       {"title": "A", "poster_url": "javascript:alert(1)"}, {"title": "A", "genre_ids": ["99"]},
                       {"title": "A", "genre_ids": ["1; DROP TABLE movies"]}):
            with self.subTest(fields=fields):
                self.assertTrue(self.parse(**fields)[2])


class CatalogTestCase(WatchTestCase):
    def setUp(self):
        super().setUp()           # movie 1 'Test Movie' (2001, tmdb 501, Comedy + Drama), movie 2 'No Runtime'
        self.client = self.app.test_client()
        self.genre = {r["name"]: r["genre_id"] for r in self.rows("SELECT genre_id, name FROM genres")}

    def as_admin(self):
        self.login("admin", "adminpass")

    def movie(self, title):
        rows = self.rows("SELECT * FROM movies WHERE title = %(t)s", {"t": title})
        return rows[0] if rows else None

    def tags(self, movie_id):
        return {r["name"] for r in self.rows(
            "SELECT g.name FROM movie_genres mg JOIN genres g USING (genre_id) WHERE mg.movie_id = %(m)s",
            {"m": movie_id})}


class AccessTest(CatalogTestCase):
    WRITES = ("/admin/catalog/new", "/admin/catalog/1/edit", "/admin/catalog/1/delete",
              "/admin/catalog/genres", "/admin/catalog/genres/1/rename", "/admin/catalog/genres/1/delete")

    def test_only_admins_can_read_or_write(self):
        for path in ("/admin/catalog",) + self.WRITES:
            self.assertEqual(self.client.get(path).status_code if "genres" not in path
                             else self.client.post(path).status_code, 302, path)
        self.login()                                             # alice is a regular user
        for path in self.WRITES:
            self.assertEqual(self.client.post(path, data={"title": "Hack", "name": "Hack"}).status_code, 403, path)
        self.assertIsNone(self.movie("Hack"))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM movies")[0]["n"], 2)

    def test_role_check_inside_the_sql(self):
        """Part 2 query 10: even past the route check, a non-admin actor inserts nothing."""
        with self.app.test_request_context():
            from recco import db
            conn = db.get_db()
            with conn.cursor() as cur:
                n = cur.execute(catalog.INSERT_MOVIE_SQL, {
                    "title": "Sneaky", "release_year": None, "runtime": None, "tmdb_id": None,
                    "poster_url": None, "actor_id": self.ids["alice"]})
                self.assertEqual(n, 0)
                n = cur.execute(catalog.DELETE_MOVIE_SQL, {"movie_id": 1, "actor_id": self.ids["alice"]})
                self.assertEqual(n, 0)
            conn.rollback()
        self.assertIsNotNone(self.movie("Test Movie"))


class MovieCrudTest(CatalogTestCase):
    def test_list_search_and_paging(self):
        self.as_admin()
        html = self.client.get("/admin/catalog").get_data(as_text=True)
        self.assertIn("Test Movie", html)
        self.assertIn("Comedy, Drama", html)
        html = self.client.get("/admin/catalog?q=runtime").get_data(as_text=True)
        self.assertIn("No Runtime", html)
        self.assertNotIn(">Test Movie<", html)
        html = self.client.get("/admin/catalog?q=%25").get_data(as_text=True)   # % is literal
        self.assertIn("No movies found", html)
        self.assertEqual(self.client.get("/admin/catalog?page=abc").status_code, 200)

    def test_add_movie_with_genres(self):
        self.as_admin()
        resp = self.client.post("/admin/catalog/new", data={
            "title": "Brand New", "release_year": "2026", "runtime": "120", "tmdb_id": "999001",
            "poster_url": "", "genre_ids": [str(self.genre["Action"]), str(self.genre["Sci-Fi"])]})
        self.assertEqual(resp.status_code, 302)
        movie = self.movie("Brand New")
        self.assertEqual((movie["release_year"], movie["runtime"], movie["tmdb_id"], movie["poster_url"]),
                         (2026, 120, 999001, None))
        self.assertTrue(resp.headers["Location"].endswith(f"/admin/catalog/{movie['movie_id']}/edit"))
        self.assertEqual(self.tags(movie["movie_id"]), {"Action", "Sci-Fi"})
        self.assertIn("Brand New", self.client.get(f"/movies/{movie['movie_id']}").get_data(as_text=True))

    def test_duplicates_are_rejected_without_partial_writes(self):
        self.as_admin()
        resp = self.client.post("/admin/catalog/new", data={"title": "Test Movie", "release_year": "2001",
                                                            "genre_ids": [str(self.genre["Horror"])]})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("title and release year already exists", resp.get_data(as_text=True))
        resp = self.client.post("/admin/catalog/new", data={"title": "Other", "tmdb_id": "501"})
        self.assertIn("TMDB id", resp.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM movies")[0]["n"], 2)
        self.assertEqual(self.tags(1), {"Comedy", "Drama"})

    def test_bad_input_shows_errors_and_is_escaped(self):
        self.as_admin()
        resp = self.client.post("/admin/catalog/new", data={"title": "<script>x</script>", "release_year": "3000"})
        self.assertEqual(resp.status_code, 400)
        html = resp.get_data(as_text=True)
        self.assertIn("Release year must be", html)
        self.assertNotIn("<script>x", html)
        self.assertIsNone(self.movie("<script>x</script>"))

    def test_edit_replaces_fields_and_genres(self):
        self.as_admin()
        self.assertIn('value="Test Movie"', self.client.get("/admin/catalog/1/edit").get_data(as_text=True))
        resp = self.client.post("/admin/catalog/1/edit", data={
            "title": "Test Movie (Director's Cut)", "release_year": "2002", "runtime": "130",
            "tmdb_id": "501", "poster_url": "https://image.tmdb.org/t/p/w342/y.jpg",
            "genre_ids": [str(self.genre["Horror"])]})
        self.assertEqual(resp.status_code, 302)
        movie = self.rows("SELECT * FROM movies WHERE movie_id = 1")[0]
        self.assertEqual((movie["title"], movie["release_year"], movie["runtime"]),
                         ("Test Movie (Director's Cut)", 2002, 130))
        self.assertEqual(self.tags(1), {"Horror"})
        self.client.post("/admin/catalog/1/edit", data={"title": "Test Movie"})      # no genres at all
        self.assertEqual(self.tags(1), set())
        self.assertEqual(self.client.get("/admin/catalog/999/edit").status_code, 404)

    def test_edit_to_a_duplicate_keeps_old_values(self):
        self.as_admin()
        resp = self.client.post("/admin/catalog/2/edit", data={"title": "Test Movie", "release_year": "2001",
                                                              "genre_ids": [str(self.genre["Action"])]})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.rows("SELECT title FROM movies WHERE movie_id = 2")[0]["title"], "No Runtime")
        self.assertEqual(self.tags(2), set())                    # genre change rolled back too

    def test_delete_confirms_then_cascades(self):
        u = self.ids
        support.execute_checked(self.conn, """
            INSERT INTO ratings (user_id, movie_id, score) VALUES (%(alice)s, 1, 4.0)""", u)
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress) VALUES (%(alice)s, 1, 50)""", u)
        support.execute_checked(self.conn, "INSERT INTO watchlist (user_id, movie_id) VALUES (%(admin)s, 1)", u)
        self.conn.commit()
        self.as_admin()
        html = self.client.get("/admin/catalog/1/delete").get_data(as_text=True)
        self.assertIn('Delete "Test Movie"', html)
        self.assertIsNotNone(self.movie("Test Movie"))           # GET does not delete
        resp = self.client.post("/admin/catalog/1/delete")
        self.assertEqual(resp.status_code, 302)
        self.assertIsNone(self.movie("Test Movie"))
        for table in ("ratings", "view_events", "watchlist", "movie_genres"):
            self.assertEqual(self.rows(f"SELECT COUNT(*) AS n FROM {table} WHERE movie_id = 1")[0]["n"], 0, table)
        self.assertEqual(self.client.post("/admin/catalog/1/delete").status_code, 404)


class GenreTest(CatalogTestCase):
    def test_add_rename_and_delete_unused_genre(self):
        self.as_admin()
        self.client.post("/admin/catalog/genres", data={"name": "  Film   Noir "})
        gid = self.rows("SELECT genre_id FROM genres WHERE name = 'Film Noir'")[0]["genre_id"]
        self.client.post(f"/admin/catalog/genres/{gid}/rename", data={"name": "Noir"})
        self.assertEqual(self.rows("SELECT name FROM genres WHERE genre_id = %(g)s", {"g": gid})[0]["name"], "Noir")
        resp = self.client.post(f"/admin/catalog/genres/{gid}/delete", follow_redirects=True)
        self.assertIn("Deleted the genre", resp.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM genres WHERE genre_id = %(g)s", {"g": gid})[0]["n"], 0)

    def test_used_genre_cannot_be_deleted_and_names_are_unique(self):
        self.as_admin()
        resp = self.client.post(f"/admin/catalog/genres/{self.genre['Comedy']}/delete", follow_redirects=True)
        self.assertIn("still used by movies", resp.get_data(as_text=True))
        self.assertEqual(self.tags(1), {"Comedy", "Drama"})
        resp = self.client.post("/admin/catalog/genres", data={"name": "Drama"}, follow_redirects=True)
        self.assertIn("already exists", resp.get_data(as_text=True))
        resp = self.client.post("/admin/catalog/genres", data={"name": " "}, follow_redirects=True)
        self.assertIn("Genre name is required", resp.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
