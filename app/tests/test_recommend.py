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
from unittest import mock

from recco import db, recommend
from tests import support
from tests.test_watch import WatchTestCase

GEN = datetime(2026, 12, 1, 12, 0, 0)


class RecommendTestCase(WatchTestCase):
    # The fixture has 2-4 ratings per movie, so these tests run the genre list with the
    # Part 2 threshold of 3. The production threshold (30) is tested in ThresholdTest.
    MIN_RATINGS = 3

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(recommend, "MIN_RATINGS", self.MIN_RATINGS)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(recommend, "MIN_CO_USERS", 1)   # only 2-3 raters per movie
        patcher.start()
        self.addCleanup(patcher.stop)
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

    def test_item_cf_uses_liked_seeds_and_cosine(self):
        self.generate()
        rows = self.stored("item_cf")
        self.assertEqual({r["seed_movie_id"] for r in rows}, {10})     # 11 was rated 3.0: not a seed
        # Fans of 10 (admin, legacy, so 2) also liked 12 (2 of its 2 likers), 13 (2 of 3), 14 (1 of 2).
        # cosine = co / SQRT(likers * 2): 12 = 1.0, 13 = 0.816, 14 = 0.5.
        self.assertEqual([r["movie_id"] for r in rows], [12, 13, 14])
        scores = self.rows("""SELECT movie_id, score FROM recommendations WHERE strategy = 'item_cf'
                              ORDER BY rec_rank""")
        self.assertEqual([float(r["score"]) for r in scores], [1.0, 0.816, 0.5])

    def test_item_cf_needs_enough_fans_in_common(self):
        recommend.MIN_CO_USERS = 2
        self.generate()
        self.assertEqual([r["movie_id"] for r in self.stored("item_cf")], [12, 13])   # 14: 1 fan in common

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
        self.assertEqual(first["watched-10"], [17])                  # co-watch: what is left
        shown = self.rows("SELECT COUNT(*) AS n FROM recommendations WHERE shown_at IS NOT NULL")[0]["n"]
        self.assertEqual(shown, 5)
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


class CoWatchTest(RecommendTestCase):
    """co_watch: "watched" = rated at any score or played to WATCHED_PROGRESS percent."""

    def test_co_watch_counts_any_rating_not_only_likes(self):
        counts = self.generate()
        # alice's most recently watched: 11 (rated 11-02), then 10. Nobody else watched 11.
        # Watchers of 10 besides alice: admin, legacy. Both watched 12, 13, 14, 16 (3 watchers each)
        # and 17 (2 watchers, both rated it 2.0): 17 = 2/SQRT(2*2) = 1.0, the rest 2/SQRT(3*2).
        rows = self.stored("co_watch")
        self.assertEqual({r["seed_movie_id"] for r in rows}, {10})
        self.assertEqual([r["movie_id"] for r in rows], [17, 14, 16, 13, 12])   # ties: by title
        self.assertEqual((counts["co_watch"], counts["watch_seeds"]), (5, 2))
        self.assertNotIn(17, [r["movie_id"] for r in self.stored("item_cf")])  # disliked: not co-like

    def test_plays_count_as_watched_from_the_threshold(self):
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress, viewed_at) VALUES
              (%(alice)s, 16, %(p)s, '2026-11-20'), (%(alice)s, 15, %(low)s, '2026-11-21')""",
            dict(self.ids, p=recommend.WATCHED_PROGRESS, low=recommend.WATCHED_PROGRESS - 1))
        self.conn.commit()
        self.generate()
        # Seeds: 16 (played to the threshold, newest), then 11; 15 was played too little.
        seeds = self.rows("""SELECT DISTINCT seed_movie_id FROM recommendations WHERE strategy = 'co_watch'""")
        self.assertEqual({r["seed_movie_id"] for r in seeds}, {16})            # 11 has no other watchers

    def test_strategy_flag_keeps_the_two_lists_apart(self):
        self.generate()
        rows = self.rows("""SELECT strategy, COUNT(*) AS n FROM recommendations
                            WHERE seed_movie_id = 10 GROUP BY strategy ORDER BY strategy""")
        self.assertEqual([(r["strategy"], r["n"]) for r in rows], [("co_watch", 5), ("item_cf", 3)])
        with self.assertRaises(Exception):                                   # rec_seed_strategy_chk
            support.execute_checked(self.conn, """
                INSERT INTO recommendations (user_id, movie_id, strategy, seed_movie_id, rec_rank, score, generated_at)
                VALUES (%(alice)s, 12, 'co_watch', NULL, 1, 1, '2026-12-01')""", self.ids)
        self.conn.rollback()

    def test_rows_on_the_page_do_not_repeat_movies_across_lists(self):
        self.generate()
        self.login()
        rows = self.rows_api()
        # Served in order: genre (13, 12, 16), co-like of 10, co-watch of 10. The 24-hour
        # rule drops what an earlier personal list already showed.
        self.assertEqual(rows["for-you"], [13, 12, 16])
        self.assertEqual(rows["because-10"], [14])
        self.assertEqual(rows["watched-10"], [17])
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Because You Watched Seed Space", html)
        self.assertIn("Because You Liked Seed Space", html)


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
        for needle in ("genre", "item_cf", "co_watch", "popular", "Regenerate for every user"):
            self.assertIn(needle, html)
        self.assertEqual(self.rows("""SELECT COUNT(*) AS n FROM recommendations
                                      WHERE user_id = %(u)s AND strategy = 'genre'""",
                                   {"u": self.ids["alice"]})[0]["n"], 3)



class ThresholdTest(RecommendTestCase):
    """Genre picks need MIN_RATINGS = 30 ratings (docs/recommendations.md)."""
    MIN_RATINGS = 30

    def test_production_threshold_is_30(self):
        self.assertEqual(recommend.MIN_RATINGS, 30)
        self.generate()
        self.assertEqual(list(self.stored("genre")), [])            # every fixture movie has < 30 ratings

    def test_movie_with_30_ratings_qualifies(self):
        for i in range(30):
            support.execute_checked(self.conn, """
                INSERT INTO users (username, email, password_hash) VALUES (%(n)s, %(e)s, '!')""",
                {"n": f"rater{i}", "e": f"rater{i}@movielens.invalid"})
            support.execute_checked(self.conn, """
                INSERT INTO ratings (user_id, movie_id, score) VALUES (LAST_INSERT_ID(), 16, 4.0)""")
        self.conn.commit()
        self.generate()                                             # 16: 33 ratings; 12, 13: 3 each
        self.assertEqual([r["movie_id"] for r in self.stored("genre")], [16])


class AutoRegenerateTest(RecommendTestCase):
    """Lists older than STALE_AFTER_HOURS are regenerated on the next visit (all three strategies)."""

    def runs(self, strategy=None):
        sql = "SELECT COUNT(DISTINCT generated_at) AS n FROM recommendations WHERE user_id = %(u)s"
        if strategy:
            sql += " AND strategy = %(s)s"
        return self.rows(sql, {"u": self.ids["alice"], "s": strategy})[0]["n"]

    def age_lists(self, hours):
        support.execute_checked(self.conn, "UPDATE recommendations SET generated_at = generated_at - INTERVAL %(h)s HOUR",
                                {"h": hours})
        self.conn.commit()

    def test_fresh_lists_are_reused(self):
        self.login()
        first = self.rows_api()
        self.age_lists(23)
        self.assertEqual(self.rows_api(), first)
        self.assertEqual(self.runs(), 1)

    def test_lists_older_than_24_hours_are_regenerated_including_item_cf(self):
        self.login()
        self.rows_api()
        self.age_lists(25)
        support.execute_checked(self.conn, "UPDATE recommendations SET shown_at = NULL")   # 24-hour rule passed too
        self.conn.commit()
        rows = self.rows_api()
        self.assertEqual((self.runs("genre"), self.runs("item_cf")), (2, 2))
        newest = self.rows("""SELECT strategy, MAX(generated_at) AS g FROM recommendations
                              WHERE user_id = %(u)s GROUP BY strategy""", {"u": self.ids["alice"]})
        self.assertEqual(len({r["g"] for r in newest}), 1)              # genre and item_cf from the same new run
        self.assertEqual(rows["for-you"], [13, 12, 16])

    def test_concurrent_visits_regenerate_once(self):
        with self.app.app_context():
            recommend.generate_for_user(db.get_db(), self.ids["alice"], GEN)     # a week old
        uid, done = self.ids["alice"], []
        ConcurrencyTest.run_parallel(self, *(lambda conn: done.append(recommend.refresh_if_stale(conn, uid))
                                             for _ in range(4)))
        self.assertEqual(self.runs(), 2)                                # the old run + exactly one new one
        self.assertEqual(sum(r is not None for r in done), 1)

    def test_empty_results(self):
        """A user with no candidate at all gets no rows and no error."""
        support.execute_checked(self.conn, "DELETE FROM ratings")
        support.execute_checked(self.conn, "DELETE FROM user_genres")
        self.conn.commit()
        self.login()
        self.assertEqual(self.rows_api(), {})
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations")[0]["n"], 0)
        self.assertIn("No recommendations yet", self.client.get("/home").get_data(as_text=True))


class TrendingRuleTest(RecommendTestCase):
    """A new run with nothing trending hides the older trending list."""

    def setUp(self):
        super().setUp()
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress, viewed_at) VALUES
              (%(admin)s, 15, 10, UTC_TIMESTAMP()), (%(legacy)s, 15, 10, UTC_TIMESTAMP())""", self.ids)
        self.conn.commit()

    def test_old_trending_is_not_shown_after_an_empty_trending_run(self):
        self.login()
        self.assertEqual(self.rows_api()["trending-for-you"], [15])
        support.execute_checked(self.conn, "DELETE FROM view_events")      # nobody watched anything this week
        self.conn.commit()
        self.client.post("/recommendations/refresh")
        rows = self.rows_api()
        self.assertNotIn("trending-for-you", rows)
        self.assertIn("for-you", rows)                                   # the other lists are unaffected
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations WHERE strategy = 'popular'")[0]["n"], 1)

    def test_new_trending_list_replaces_the_old_one(self):
        self.login()
        self.rows_api()
        support.execute_checked(self.conn, """
            INSERT INTO view_events (user_id, movie_id, progress, viewed_at) VALUES
              (%(admin)s, 17, 10, UTC_TIMESTAMP()), (%(legacy)s, 17, 10, UTC_TIMESTAMP()),
              (%(ml_user_1)s, 17, 10, UTC_TIMESTAMP())""", self.ids)
        self.conn.commit()
        self.client.post("/recommendations/refresh")
        self.assertEqual(self.rows_api()["trending-for-you"], [17, 15])


class AdminPreviewTest(RecommendTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.app.test_client()
        self.login("admin", "adminpass", client=self.admin)

    def test_preview_does_not_generate_or_stamp(self):
        html = self.admin.get(f"/admin/recommendations?preview={self.ids['alice']}").get_data(as_text=True)
        self.assertIn("What alice would see now", html)
        self.assertIn("No list to show yet", html)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations")[0]["n"], 0)
        self.generate(gen_at=None)
        html = self.admin.get(f"/admin/recommendations?preview={self.ids['alice']}").get_data(as_text=True)
        for needle in ("Recommended for You", "Because You Liked Seed Space", "Space Three"):
            self.assertIn(needle, html)
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM recommendations WHERE shown_at IS NOT NULL")[0]["n"], 0)
        self.login()                                                    # alice then sees the same first list
        self.assertEqual(self.rows_api()["for-you"], [13, 12, 16])

    def test_preview_only_for_users_who_can_sign_in(self):
        html = self.admin.get(f"/admin/recommendations?preview={self.ids['ml_user_1']}").get_data(as_text=True)
        self.assertNotIn("would see now", html)
        self.assertNotIn("ml_user_1", html)
        self.assertEqual(self.admin.get("/admin/recommendations?preview=abc").status_code, 200)

    def test_regenerate_one_user(self):
        resp = self.admin.post("/admin/recommendations", data={"user_id": str(self.ids["alice"])})
        self.assertEqual(resp.status_code, 302)
        self.assertIn(f"preview={self.ids['alice']}", resp.headers["Location"])
        users = self.rows("SELECT DISTINCT user_id FROM recommendations")
        self.assertEqual([r["user_id"] for r in users], [self.ids["alice"]])
        resp = self.admin.post("/admin/recommendations", data={"user_id": str(self.ids["ml_user_1"])},
                               follow_redirects=True)
        self.assertIn("Pick a user who can sign in", resp.get_data(as_text=True))
        self.login()
        self.assertEqual(self.client.post("/admin/recommendations", data={"user_id": str(self.ids["alice"])}).status_code,
                         403)

if __name__ == "__main__":
    import unittest
    unittest.main()
