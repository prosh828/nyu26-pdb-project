"""Tests for use cases 8 and 12: personal recommendations (recco/recommend.py).

Integration tests against the isolated `recco_test` database only (see
tests/support.py). Run (inside the app container):
    python -m unittest discover -s tests -t . -v

Fixture (on top of WatchTestCase's users admin, alice, legacy, ml_user_1):
  movies 10-17, genres Action / Comedy / Drama / Horror / Sci-Fi.
  alice: favourite genre Sci-Fi; liked 10 (Sci-Fi, 5.0); rated 11 (3.0).
  Other users rate so that 12, 13, 14 have 3+ ratings and are liked by fans of 10.
"""
import threading
from datetime import datetime, timedelta

from recco import db, recommend
from tests import support
from tests.test_watch import WatchTestCase

GEN = datetime(2026, 12, 1, 12, 0, 0)


class RecommendTestCase(WatchTestCase):
    def setUp(self):
        super().setUp()
        support.execute_checked(self.conn, "DELETE FROM recommendations")
        support.execute_checked(self.conn, """
            INSERT INTO movies (movie_id, title, release_year) VALUES
              (10, 'Seed Space', 2010), (11, 'Meh Space', 2011), (12, 'Space Two', 2012),
              (13, 'Space Three', 2013), (14, 'Laugh Four', 2014), (15, 'Horror Five', 2015),
              (16, 'Space Six', 2016), (17, 'Space Seven', 2017)""")
        support.execute_checked(self.conn, """
            INSERT INTO movie_genres (movie_id, genre_id)
            SELECT m.movie_id, g.genre_id FROM movies m JOIN genres g
              ON (m.movie_id IN (10, 11, 12, 13, 16, 17) AND g.name = 'Sci-Fi')
              OR (m.movie_id = 14 AND g.name = 'Comedy') OR (m.movie_id = 15 AND g.name = 'Horror')""")
        support.execute_checked(self.conn, """
            INSERT INTO user_genres (user_id, genre_id)
            SELECT %(alice)s, genre_id FROM genres WHERE name = 'Sci-Fi'""", self.ids)
        support.execute_checked(self.conn, """
            INSERT INTO ratings (user_id, movie_id, score, rated_at) VALUES
              (%(alice)s, 10, 5.0, '2026-11-01'), (%(alice)s, 11, 3.0, '2026-11-02'),
              (%(admin)s, 10, 4.5, '2026-11-01'), (%(legacy)s, 10, 4.0, '2026-11-01'),
              (%(admin)s, 12, 4.0, '2026-11-01'), (%(legacy)s, 12, 4.5, '2026-11-01'), (%(ml_user_1)s, 12, 3.0, '2026-11-01'),
              (%(admin)s, 13, 5.0, '2026-11-01'), (%(legacy)s, 13, 5.0, '2026-11-01'), (%(ml_user_1)s, 13, 5.0, '2026-11-01'),
              (%(admin)s, 14, 4.5, '2026-11-01'), (%(legacy)s, 14, 2.0, '2026-11-01'), (%(ml_user_1)s, 14, 4.0, '2026-11-01'),
              (%(admin)s, 16, 3.0, '2026-11-01'), (%(legacy)s, 16, 3.0, '2026-11-01'), (%(ml_user_1)s, 16, 3.0, '2026-11-01'),
              (%(admin)s, 17, 2.0, '2026-11-01'), (%(legacy)s, 17, 2.0, '2026-11-01')""", self.ids)
        self.conn.commit()

    def generate(self, username="alice", gen_at=GEN):
        with self.app.app_context():
            return recommend.generate_for_user(db.get_db(), self.ids[username], gen_at)

    def stored(self, strategy, username="alice"):
        return self.rows("""
            SELECT movie_id, rec_rank, seed_movie_id FROM recommendations
            WHERE user_id = %(u)s AND strategy = %(s)s
              AND generated_at = (SELECT MAX(generated_at) FROM recommendations
                                  WHERE user_id = %(u)s AND strategy = %(s)s)
            ORDER BY seed_key, rec_rank""", {"u": self.ids[username], "s": strategy})

    def rows_api(self):
        resp = self.client.get("/api/recommendations")
        self.assertEqual(resp.status_code, 200)
        return {r["key"]: [m["movie_id"] for m in r["movies"]] for r in resp.get_json()["rows"]}


class GenerateTest(RecommendTestCase):
    def test_genre_list_ranked_in_sql_and_excludes_seen(self):
        counts = self.generate()
        # Sci-Fi candidates with 3+ ratings, not rated by alice: 13 (5.0), 12 (3.83), 16 (3.0).
        # 17 has 2 ratings; 10 and 11 are rated; 14/15 are not in her genres.
        self.assertEqual([(r["movie_id"], r["rec_rank"]) for r in self.stored("genre")], [(13, 1), (12, 2), (16, 3)])
        self.assertEqual(counts["genre"], 3)

    def test_item_cf_uses_liked_seeds_and_co_raters(self):
        self.generate()
        rows = self.stored("item_cf")
        self.assertEqual({r["seed_movie_id"] for r in rows}, {10})     # 11 was rated 3.0: not a seed
        # Fans of 10 (admin, legacy) also liked 13 (2 fans), 12 (2), 14 (1, admin only).
        self.assertEqual([r["movie_id"] for r in rows], [13, 12, 14])

    def test_finished_and_hidden_movies_are_excluded(self):
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress) VALUES (%(alice)s, 13, 95), (%(alice)s, 12, 50)""",
            self.ids)
        support.execute_checked(self.conn, "INSERT INTO hidden_movies (user_id, movie_id) VALUES (%(alice)s, 16)",
                                self.ids)
        self.conn.commit()
        self.generate()
        self.assertEqual([r["movie_id"] for r in self.stored("genre")], [12])   # 50% is not finished
        self.assertEqual([r["movie_id"] for r in self.stored("item_cf")], [12, 14])

    def test_new_user_gets_genre_list_from_favourites(self):
        support.execute_checked(self.conn, """
            INSERT INTO user_genres (user_id, genre_id) SELECT %(legacy)s, genre_id FROM genres WHERE name = 'Comedy'""",
            self.ids)
        self.conn.commit()
        support.execute_checked(self.conn, "DELETE FROM ratings WHERE user_id = %(legacy)s", self.ids)
        self.conn.commit()
        self.generate("legacy")
        self.assertEqual([r["movie_id"] for r in self.stored("genre", "legacy")], [])   # 14 now has 2 ratings
        support.execute_checked(self.conn, "INSERT INTO ratings (user_id, movie_id, score) VALUES (%(alice)s, 14, 4.0)",
                                self.ids)
        self.conn.commit()
        self.generate("legacy", GEN + timedelta(hours=1))
        self.assertEqual([r["movie_id"] for r in self.stored("genre", "legacy")], [14])
        self.assertEqual(list(self.stored("item_cf", "legacy")), [])             # no liked movie, no seed

    def test_each_run_appends_a_new_list(self):
        self.generate()
        self.generate()                                          # same timestamp: moved 1 s later
        runs = self.rows("""SELECT COUNT(DISTINCT generated_at) AS n FROM recommendations
                            WHERE user_id = %(u)s AND strategy = 'genre'""", {"u": self.ids["alice"]})
        self.assertEqual(runs[0]["n"], 2)

    def test_popular_list_is_trending_minus_seen(self):
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress, viewed_at) VALUES
              (%(admin)s, 15, 10, %(t)s), (%(legacy)s, 15, 10, %(t)s), (%(admin)s, 10, 10, %(t)s)""",
            dict(self.ids, t=GEN - timedelta(days=1)))
        self.conn.commit()
        self.generate()
        self.assertEqual([r["movie_id"] for r in self.stored("popular")], [15])    # 10 is rated by alice

    def test_generate_all_covers_every_user(self):
        with self.app.app_context():
            summary = recommend.generate_all(db.get_db(), GEN)
        self.assertEqual(summary["users"], 3)                       # ml_user_1 ('!' hash) cannot sign in
        self.assertEqual(self.rows("""SELECT COUNT(*) AS n FROM recommendations r JOIN users u USING (user_id)
                                      WHERE u.password_hash = '!'""")[0]["n"], 0)
        with self.app.app_context():
            summary = recommend.generate_all(db.get_db(), GEN + timedelta(hours=1), include_imported=True)
        self.assertEqual(summary["users"], 4)
        users = self.rows("SELECT COUNT(DISTINCT user_id) AS n FROM recommendations WHERE strategy = 'genre'")
        self.assertGreaterEqual(users[0]["n"], 1)
        self.assertEqual(summary["genre"], self.rows(
            "SELECT COUNT(*) AS n FROM recommendations WHERE strategy = 'genre' AND generated_at = %(t)s",
            {"t": GEN + timedelta(hours=1)})[0]["n"])


class ServeTest(RecommendTestCase):
    def test_serving_stamps_shown_and_refresh_shows_the_same_list(self):
        self.login()
        first = self.rows_api()          # generated on first visit (no stored list yet)
        self.assertEqual(first["for-you"], [13, 12, 16])
        # 13 and 12 were shown in the genre list, so the 24-hour rule keeps them out of
        # "Because you liked Seed Space"; only 14 is left there.
        self.assertEqual(first["because-10"], [14])
        shown = self.rows("SELECT COUNT(*) AS n FROM recommendations WHERE shown_at IS NOT NULL")[0]["n"]
        self.assertEqual(shown, 4)
        stamps = self.rows("SELECT rec_id, shown_at FROM recommendations WHERE shown_at IS NOT NULL ORDER BY rec_id")
        self.assertEqual(self.rows_api(), first)                    # refresh: same list
        self.assertEqual(self.rows("SELECT rec_id, shown_at FROM recommendations WHERE shown_at IS NOT NULL "
                                   "ORDER BY rec_id"), stamps)       # first shown_at kept

    def test_rows_drop_movies_rated_or_hidden_after_generation(self):
        self.login()
        self.rows_api()
        self.client.put("/api/movies/13/rating", json={"score": 4.5})
        self.client.put("/api/hidden/12")
        self.assertEqual(self.rows_api()["for-you"], [16])

    def test_empty_new_run_keeps_serving_the_previous_list(self):
        """A run with no candidates stores nothing; the earlier list is still served,
        minus anything rated, finished or hidden since."""
        self.login()
        self.rows_api()                                             # 13, 12, 16 shown now
        self.client.post("/recommendations/refresh")                # all shown < 24 h ago: no new genre rows
        self.client.put("/api/hidden/16")
        self.assertEqual(self.rows_api()["for-you"], [13, 12])

    def test_new_list_skips_movies_shown_in_last_24_hours(self):
        self.login()
        self.rows_api()                                             # 13, 12, 16 shown now
        resp = self.client.post("/recommendations/refresh")
        self.assertEqual(resp.status_code, 302)
        runs = self.rows("""SELECT COUNT(DISTINCT generated_at) AS n FROM recommendations
                            WHERE user_id = %(u)s AND strategy = 'genre'""", {"u": self.ids["alice"]})
        self.assertEqual(runs[0]["n"], 1)       # every candidate was shown < 24 h ago: no new genre rows
        support.execute_checked(self.conn, "UPDATE recommendations SET shown_at = shown_at - INTERVAL 2 DAY, "
                                "generated_at = generated_at - INTERVAL 2 DAY")
        self.conn.commit()
        self.client.post("/recommendations/refresh")
        self.assertEqual([r["movie_id"] for r in self.stored("genre")], [13, 12, 16])

    def test_rows_on_home_and_landing_and_login_required(self):
        self.assertEqual(self.client.get("/api/recommendations").status_code, 401)
        self.assertEqual(self.client.post("/recommendations/refresh").status_code, 302)   # to /login
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations")[0]["n"], 0)
        self.assertNotIn("Recommended for You", self.client.get("/").get_data(as_text=True))
        self.login()
        home = self.client.get("/home").get_data(as_text=True)
        for needle in ("Your recommendations", "Recommended for You", "Because You Liked Seed Space",
                       "Refresh my recommendations"):
            self.assertIn(needle, home)
        self.assertIn("Recommended for You", self.client.get("/").get_data(as_text=True))


class ConcurrencyTest(RecommendTestCase):
    """Two requests for the same user at the same moment (double click, two tabs)."""

    def run_parallel(self, *jobs):
        errors, barrier = [], threading.Barrier(len(jobs))

        def worker(job):
            conn = support.connect_test_db()
            try:
                barrier.wait()
                job(conn)
            except Exception as exc:          # collected and reported by the test
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(job,)) for job in jobs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(errors, [])

    def test_parallel_generation_gets_distinct_run_times(self):
        uid = self.ids["alice"]
        self.run_parallel(*(lambda conn: recommend.generate_for_user(conn, uid, GEN) for _ in range(4)))
        runs = self.rows("""SELECT COUNT(DISTINCT generated_at) AS runs, COUNT(*) AS n FROM recommendations
                            WHERE user_id = %(u)s AND strategy = 'item_cf'""", {"u": uid})[0]
        self.assertEqual(runs["runs"], 4)                       # no UNIQUE error, four separate runs

    def test_parallel_serving_keeps_the_24_hour_rule(self):
        uid = self.ids["alice"]
        with self.app.app_context():
            recommend.generate_for_user(db.get_db(), uid)
        # genre list: 13, 12, 16; "Because you liked 10": 13, 12, 14. Serve both at once.
        for _ in range(3):
            support.execute_checked(self.conn, "UPDATE recommendations SET shown_at = NULL")
            self.conn.commit()
            self.run_parallel(lambda conn: recommend.serve(conn, uid, "genre"),
                              lambda conn: recommend.serve(conn, uid, "item_cf", 10))
            both = self.rows("""SELECT movie_id FROM recommendations
                                WHERE user_id = %(u)s AND shown_at IS NOT NULL AND strategy <> 'popular'
                                GROUP BY movie_id HAVING COUNT(DISTINCT strategy) > 1""", {"u": uid})
            self.assertEqual(list(both), [])                    # no movie shown in both lists


class AdminRegenerateTest(RecommendTestCase):
    def test_only_admins_and_regenerate_all(self):
        self.assertEqual(self.client.get("/admin/recommendations").status_code, 302)
        self.login()
        self.assertEqual(self.client.post("/admin/recommendations").status_code, 403)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations")[0]["n"], 0)
        admin = self.app.test_client()
        self.login("admin", "adminpass", client=admin)
        resp = admin.post("/admin/recommendations", follow_redirects=True)
        html = resp.get_data(as_text=True)
        self.assertIn("Regenerated the lists of 3 users", html)
        self.assertIn("3 of 4 users", html)
        for needle in ("genre", "item_cf", "popular", "Regenerate for every user"):
            self.assertIn(needle, html)
        self.assertEqual(self.rows("""SELECT COUNT(*) AS n FROM recommendations
                                      WHERE user_id = %(u)s AND strategy = 'genre'""",
                                   {"u": self.ids["alice"]})[0]["n"], 3)


if __name__ == "__main__":
    import unittest
    unittest.main()
