"""Tests for the stored genre / popular recommendation lists (recco/recommend.py, queries 8 and 9)
and the admin Recommendations page.

Integration tests against the isolated `recco_test` database only (see
tests/support.py). Run (inside the app container):
    python -m unittest discover -s tests -t . -v
"""
import unittest

from recco import db, recommend
from tests import support
from tests.test_watch import WatchTestCase


class RecommendTestCase(WatchTestCase):
    """Movies (on top of WatchTestCase's 1: Comedy+Drama, 2: no genre):
         3 Sci-Fi  avg 4.67    4 Sci-Fi avg 4.0    6 Sci-Fi avg 3.0
         5 Horror  avg 5.0     7 Sci-Fi, only 2 ratings (below the minimum of 3)
       alice likes Sci-Fi and rated movie 1 (4.5), so Comedy and Drama are in her taste too.
       Last 7 days: movie 5 watched by admin + legacy, movie 3 by admin, movie 1 by admin.
       10 days ago: movie 4 watched by everyone (not trending)."""

    def setUp(self):
        super().setUp()
        self._saved_min = recommend.GENRE_MIN_RATINGS
        recommend.GENRE_MIN_RATINGS = 3      # the fixtures have 3 ratings per movie
        self.addCleanup(setattr, recommend, "GENRE_MIN_RATINGS", self._saved_min)
        u = self.ids
        support.execute_checked(self.conn, """
            INSERT INTO movies (movie_id, title, release_year) VALUES
              (3, 'Sci One', 2003), (4, 'Sci Two', 2004), (5, 'Horror One', 2005),
              (6, 'Sci Three', 2006), (7, 'Sci Few', 2007)""")
        support.execute_checked(self.conn, """
            INSERT INTO movie_genres (movie_id, genre_id)
            SELECT m.movie_id, g.genre_id
            FROM (SELECT 3 AS movie_id, 'Sci-Fi' AS name UNION ALL SELECT 4, 'Sci-Fi'
                  UNION ALL SELECT 5, 'Horror' UNION ALL SELECT 6, 'Sci-Fi' UNION ALL SELECT 7, 'Sci-Fi') m
            JOIN genres g ON g.name = m.name""")
        support.execute_checked(self.conn, """
            INSERT INTO user_genres (user_id, genre_id)
            SELECT %(alice)s, genre_id FROM genres WHERE name = 'Sci-Fi'""", u)
        scores = {1: (4, 4, 4), 3: (5, 5, 4), 4: (4, 4, 4), 5: (5, 5, 5), 6: (3, 3, 3), 7: (5, 5)}
        raters = ("admin", "legacy", "ml_user_1")
        for movie_id, values in scores.items():
            for rater, score in zip(raters, values):
                support.execute_checked(self.conn, """
                    INSERT INTO ratings (user_id, movie_id, score) VALUES (%(u)s, %(m)s, %(s)s)""",
                    {"u": u[rater], "m": movie_id, "s": score})
        support.execute_checked(self.conn, """
            INSERT INTO ratings (user_id, movie_id, score) VALUES (%(alice)s, 1, 4.5)""", u)
        views = [("admin", 5, 1), ("legacy", 5, 2), ("admin", 3, 1), ("admin", 1, 1)] + \
                [(who, 4, 10) for who in ("admin", "legacy", "ml_user_1")]
        for who, movie_id, days_ago in views:
            support.execute_checked(self.conn, """
                INSERT INTO view_events (user_id, movie_id, progress, viewed_at)
                VALUES (%(u)s, %(m)s, 50, NOW() - INTERVAL %(d)s DAY)""",
                {"u": u[who], "m": movie_id, "d": days_ago})
        self.conn.commit()

    # helpers: the app code runs on its own connection to recco_test
    def regenerate(self, username="alice", strategies=recommend.STRATEGIES):
        with self.app.app_context():
            return recommend.regenerate(db.get_db(), self.ids[username], strategies)

    def served(self, strategy, username="alice", stamp=True):
        with self.app.app_context():
            return [m["movie_id"] for m in recommend.serve(db.get_db(), self.ids[username], strategy, stamp)]

    def stored(self, strategy, username="alice"):
        return self.rows("""
            SELECT movie_id, rec_rank, score, generated_at, shown_at FROM recommendations
            WHERE user_id = %(u)s AND strategy = %(s)s ORDER BY generated_at, rec_rank""",
            {"u": self.ids[username], "s": strategy})

    def age_lists(self, hours, username="alice"):
        """Move this user's lists (and their shown_at) `hours` into the past."""
        support.execute_checked(self.conn, """
            UPDATE recommendations
            SET generated_at = generated_at - INTERVAL %(h)s HOUR,
                shown_at     = shown_at     - INTERVAL %(h)s HOUR
            WHERE user_id = %(u)s""", {"u": self.ids[username], "h": hours})
        self.conn.commit()


class GenerateTest(RecommendTestCase):
    def test_genre_list_ranks_taste_movies_by_average(self):
        counts = self.regenerate()
        self.assertEqual(counts["genre"], 3)
        rows = self.stored("genre")
        self.assertEqual([(r["movie_id"], r["rec_rank"]) for r in rows], [(3, 1), (4, 2), (6, 3)])
        self.assertEqual([float(r["score"]) for r in rows], [4.667, 4.0, 3.0])
        self.assertEqual({r["generated_at"] for r in rows + self.stored("popular")}, {counts["generated_at"]})
        self.assertTrue(all(r["shown_at"] is None for r in rows))

    def test_minimum_number_of_ratings_is_applied(self):
        recommend.GENRE_MIN_RATINGS = 4      # every fixture movie has at most 3 ratings
        self.assertEqual(self.regenerate(strategies=("genre",))["genre"], 0)
        recommend.GENRE_MIN_RATINGS = 2      # now movie 7 (2 ratings, avg 5.0) qualifies and leads
        self.assertEqual(self.regenerate(strategies=("genre",))["genre"], 4)
        self.assertEqual(self.stored("genre")[0]["movie_id"], 7)

    def test_app_default_is_stricter_than_the_part2_tests(self):
        self.assertEqual(self._saved_min, 30)

    def test_popular_list_is_this_weeks_trending_minus_rated(self):
        self.assertEqual(self.regenerate()["popular"], 2)
        rows = self.stored("popular")
        self.assertEqual([(r["movie_id"], float(r["score"])) for r in rows], [(5, 2.0), (3, 1.0)])

    def test_hidden_and_finished_movies_are_left_out(self):
        support.execute_checked(self.conn, "INSERT INTO hidden_movies (user_id, movie_id) VALUES (%(alice)s, 4)", self.ids)
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress) VALUES (%(alice)s, 6, 95)""", self.ids)
        self.conn.commit()
        self.regenerate()
        self.assertEqual([r["movie_id"] for r in self.stored("genre")], [3])

    def test_movies_shown_in_the_last_24_hours_are_held_back(self):
        self.regenerate(strategies=("genre",))
        self.assertEqual(self.served("genre"), [3, 4, 6])           # now marked shown
        self.age_lists(1)
        self.assertEqual(self.regenerate(strategies=("genre",))["genre"], 0)
        self.age_lists(24)                                          # first shown 25 hours ago
        self.assertEqual(self.regenerate(strategies=("genre",))["genre"], 3)

    def test_two_runs_in_one_second_get_different_lists(self):
        first, second = self.regenerate(), self.regenerate()
        self.assertGreater(second["generated_at"], first["generated_at"])
        self.assertEqual(len(self.stored("genre")), 6)


class ServeTest(RecommendTestCase):
    def test_refresh_shows_the_same_list_and_keeps_the_first_shown_at(self):
        self.regenerate()
        self.assertEqual(self.served("genre"), [3, 4, 6])
        self.age_lists(2)
        first = [r["shown_at"] for r in self.stored("genre")]
        self.assertEqual(self.served("genre"), [3, 4, 6])
        self.assertEqual([r["shown_at"] for r in self.stored("genre")], first)

    def test_movies_rated_or_hidden_after_generation_are_dropped(self):
        self.regenerate()
        self.login()
        self.put({"score": 3}, movie_id=4)
        self.client.put("/api/hidden/5")
        self.assertEqual(self.served("genre"), [3, 6])
        self.assertEqual(self.served("popular"), [3])

    def test_preview_does_not_mark_shown(self):
        self.regenerate()
        self.assertEqual(self.served("genre", stamp=False), [3, 4, 6])
        self.assertTrue(all(r["shown_at"] is None for r in self.stored("genre")))


class MainPageTest(RecommendTestCase):
    def test_first_visit_creates_and_shows_both_rows(self):
        self.login()
        html = self.client.get("/").get_data(as_text=True)
        for row in ("for-you", "trending"):
            self.assertIn(f'aria-labelledby="row-{row}"', html)
        self.assertLess(html.index("row-for-you"), html.index("row-trending"))
        self.assertLess(html.index("row-trending"), html.index("row-popular"))     # before the public rows
        self.assertEqual([r["movie_id"] for r in self.stored("genre")], [3, 4, 6])
        self.assertTrue(all(r["shown_at"] for r in self.stored("genre")))
        self.client.get("/")                                        # refresh: same list, no new one
        self.assertEqual(len({r["generated_at"] for r in self.stored("genre")}), 1)

    def test_lists_older_than_a_day_are_regenerated(self):
        self.login()
        self.client.get("/")
        self.age_lists(recommend.STALE_AFTER_HOURS + 2)
        self.client.get("/")
        self.assertEqual(len({r["generated_at"] for r in self.stored("genre")}), 2)

    def test_old_chart_is_not_shown_when_nothing_is_trending(self):
        self.login()
        self.client.get("/")
        self.age_lists(recommend.STALE_AFTER_HOURS + 2)
        support.execute_checked(self.conn, "DELETE FROM view_events")
        self.conn.commit()
        html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("row-trending", html)
        self.assertIn("row-for-you", html)

    def test_signed_out_visitors_get_no_personal_rows(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("row-for-you", html)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations")[0]["n"], 0)


class AdminRecommendationsTest(RecommendTestCase):
    API = "/api/admin/recommendations/regenerate"

    def test_admin_only(self):
        self.assertEqual(self.client.post(self.API, json={}).status_code, 302)
        self.login()
        self.assertEqual(self.client.post(self.API, json={}).status_code, 403)
        self.assertEqual(self.client.get("/admin/recommendations").status_code, 403)

    def test_regenerate_all_app_users_or_one(self):
        self.login("admin", "adminpass")
        self.assertEqual(self.client.post(self.API, data="x").status_code, 415)
        self.assertEqual(self.client.post(self.API, json={"strategies": ["item_cf"]}).status_code, 400)
        self.assertEqual(self.client.post(self.API, json={"username": "ml_user_1"}).status_code, 404)
        body = self.client.post(self.API, json={}).get_json()
        self.assertEqual(sorted(u["username"] for u in body["users"]), ["admin", "alice", "legacy"])
        alice = next(u for u in body["users"] if u["username"] == "alice")
        self.assertEqual((alice["genre"], alice["popular"]), (3, 2))
        body = self.client.post(self.API, json={"username": "alice", "strategies": ["popular"]}).get_json()
        self.assertEqual([(u["username"], u["popular"]) for u in body["users"]], [("alice", 2)])
        self.assertNotIn("genre", body["users"][0])

    def test_page_summary_and_preview(self):
        self.regenerate()
        self.login("admin", "adminpass")
        html = self.client.get("/admin/recommendations?user=alice").get_data(as_text=True)
        self.assertIn("What alice sees now", html)
        self.assertIn("Sci One", html)
        self.assertIn("3 movies · 0 shown", html)
        self.assertTrue(all(r["shown_at"] is None for r in self.stored("genre")))   # preview is not a display


if __name__ == "__main__":
    unittest.main()
