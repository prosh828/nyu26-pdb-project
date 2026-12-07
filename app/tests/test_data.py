"""Tests for use case 11: the admin data-loading page (recco/data.py).

Integration tests against the isolated `recco_test` database only (see
tests/support.py). The import test uploads a tiny MovieLens-shaped CSV set and
runs the real import script (db/import/movielens.sql) against `recco_test`.
Run (inside the app container):
    python -m unittest discover -s tests -t . -v
"""
import io
from unittest import mock

from tests.test_watch import WatchTestCase

MOVIES = "movieId,title,genres\r\n1,\"Matrix, The (1999)\",Action|Sci-Fi\r\n2,Toy Story (1995),Animation|Children\r\n"
LINKS = "movieId,imdbId,tmdbId\r\n1,0133093,603\r\n2,0114709,862\r\n"
RATINGS = ("userId,movieId,rating,timestamp\r\n1,1,4.5,964982703\r\n1,2,3.0,964982703\r\n"
           "2,1,5.0,964982703\r\n")


def upload(movies=MOVIES, links=LINKS, ratings=RATINGS):
    return {"movies": (io.BytesIO(movies.encode()), "movies.csv"),
            "links": (io.BytesIO(links.encode()), "links.csv"),
            "ratings": (io.BytesIO(ratings.encode()), "ratings.csv")}


class DataPageTest(WatchTestCase):
    def setUp(self):
        super().setUp()           # users admin, alice, legacy and ml_user_1 (a MovieLens-style e-mail)
        self.admin = self.app.test_client()
        self.login("admin", "adminpass", client=self.admin)

    def forget_movielens(self):
        from tests import support
        support.execute_checked(self.conn, "DELETE FROM users WHERE email LIKE '%@movielens.invalid'")
        self.conn.commit()

    def test_only_admins(self):
        for method, path in (("GET", "/admin/data"), ("POST", "/admin/data/import"), ("POST", "/admin/data/posters")):
            self.assertEqual(self.client.open(path, method=method).status_code, 302, path)
        self.login()
        for method, path in (("GET", "/admin/data"), ("POST", "/admin/data/import"), ("POST", "/admin/data/posters")):
            self.assertEqual(self.client.open(path, method=method).status_code, 403, path)

    def test_status_page(self):
        html = self.admin.get("/admin/data").get_data(as_text=True)
        for needle in ("Data loading", "Movies", "Ratings", "Posters", "Import MovieLens", "Poster links"):
            self.assertIn(needle, html)
        self.assertIn("already imported", html)                    # ml_user_1 has a MovieLens e-mail
        self.forget_movielens()
        html = self.admin.get("/admin/data").get_data(as_text=True)
        self.assertIn('name="ratings"', html)

    def test_second_import_is_refused(self):
        resp = self.admin.post("/admin/data/import", data=upload(), follow_redirects=True)
        self.assertIn("already imported", resp.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM movies")[0]["n"], 2)

    def test_upload_with_wrong_file_is_rejected(self):
        self.forget_movielens()
        resp = self.admin.post("/admin/data/import", data=upload(links="hello,world\n1,2\n"), follow_redirects=True)
        self.assertIn("links.csv does not look like the MovieLens file", resp.get_data(as_text=True))
        resp = self.admin.post("/admin/data/import", data={"movies": upload()["movies"]}, follow_redirects=True)
        self.assertIn("Choose all three files", resp.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM movies")[0]["n"], 2)

    def test_upload_imports_in_one_transaction(self):
        self.forget_movielens()
        resp = self.admin.post("/admin/data/import", data=upload(), follow_redirects=True)
        self.assertIn("MovieLens imported", resp.get_data(as_text=True))
        movies = self.rows("SELECT title, release_year, tmdb_id FROM movies WHERE movie_id > 1000 ORDER BY movie_id")
        self.assertEqual([(m["title"], m["release_year"], m["tmdb_id"]) for m in movies],
                         [("The Matrix", 1999, 603), ("Toy Story", 1995, 862)])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM ratings WHERE user_id > 1000")[0]["n"], 3)
        self.assertEqual(self.rows("SELECT score FROM ratings WHERE user_id = 1001 AND movie_id = 1001")[0]["score"],
                         4.5)                                      # original half-star scale
        genres = {r["name"] for r in self.rows("SELECT name FROM genres")}
        self.assertTrue({"Action", "Sci-Fi", "Animation", "Children"} <= genres)
        resp = self.admin.post("/admin/data/import", data=upload(), follow_redirects=True)
        self.assertIn("already imported", resp.get_data(as_text=True))

    def test_bad_rows_roll_back_everything(self):
        self.forget_movielens()
        bad = RATINGS + "3,1,abc,964982703\r\n"
        resp = self.admin.post("/admin/data/import", data=upload(ratings=bad), follow_redirects=True)
        self.assertIn("nothing was imported", resp.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM movies")[0]["n"], 2)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM users WHERE user_id > 1000")[0]["n"], 0)

    def test_posters_need_a_key_and_use_tmdb(self):
        with mock.patch.dict("os.environ", {"TMDB_API_KEY": ""}):
            resp = self.admin.post("/admin/data/posters", follow_redirects=True)
        self.assertIn("TMDB_API_KEY is not set", resp.get_data(as_text=True))
        from tests import support
        support.execute_checked(self.conn, "UPDATE movies SET poster_url = NULL")
        self.conn.commit()
        with mock.patch.dict("os.environ", {"TMDB_API_KEY": "k"}), \
                mock.patch("recco.tmdb.lookup", return_value=("https://image.tmdb.org/t/p/w342/p.jpg", 120)) as look:
            resp = self.admin.post("/admin/data/posters", data={"limit": "5"}, follow_redirects=True)
        self.assertIn("1 posters saved", resp.get_data(as_text=True))  # only movie 1 has a tmdb_id
        look.assert_called_once()
        row = self.rows("SELECT poster_url, runtime FROM movies WHERE movie_id = 1")[0]
        self.assertEqual((row["poster_url"], row["runtime"]), ("https://image.tmdb.org/t/p/w342/p.jpg", 95))


if __name__ == "__main__":
    import unittest
    unittest.main()
