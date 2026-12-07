"""Tests for use case 9: the 7-day trending row and the top-rated-per-genre page
(recco/browse.py, Part 2 queries 4 and 5).

Integration tests against the isolated `recco_test` database only (see
tests/support.py). Run (inside the app container):
    python -m unittest discover -s tests -t . -v
"""
import unittest

from recco import browse
from tests import support
from tests.test_watch import WatchTestCase


class ChartsTestCase(WatchTestCase):
    def setUp(self):
        super().setUp()           # movie 1: Comedy + Drama; movie 2: no genre
        support.execute_checked(self.conn, """
            INSERT INTO movies (movie_id, title, release_year) VALUES
              (3, 'Comedy Three', 2003), (4, 'Comedy Four', 2004), (5, 'Comedy Five', 2005)""")
        support.execute_checked(self.conn, """
            INSERT INTO movie_genres (movie_id, genre_id)
            SELECT m.movie_id, g.genre_id
            FROM (SELECT 3 AS movie_id UNION ALL SELECT 4 UNION ALL SELECT 5) m
            JOIN genres g ON g.name = 'Comedy'""")
        self.conn.commit()

    def insert(self, sql, params=None):
        support.execute_checked(self.conn, sql, dict(self.ids, **(params or {})))
        self.conn.commit()


class TrendingTest(ChartsTestCase):
    def setUp(self):
        super().setUp()
        # movie 3: 3 viewers this week; movie 4: 2 viewers (4 views); movie 5: 2 viewers (2 views);
        # movie 1: watched 8 days ago only, so it is not trending.
        self.insert("""
            INSERT INTO view_events (user_id, movie_id, progress, viewed_at) VALUES
              (%(alice)s,  3, 10, UTC_TIMESTAMP() - INTERVAL 1 DAY),
              (%(admin)s,  3, 20, UTC_TIMESTAMP() - INTERVAL 2 DAY),
              (%(legacy)s, 3, 30, UTC_TIMESTAMP() - INTERVAL 3 DAY),
              (%(alice)s,  4, 10, UTC_TIMESTAMP() - INTERVAL 1 DAY),
              (%(alice)s,  4, 20, UTC_TIMESTAMP() - INTERVAL 1 DAY),
              (%(alice)s,  4, 30, UTC_TIMESTAMP() - INTERVAL 1 DAY),
              (%(admin)s,  4, 40, UTC_TIMESTAMP() - INTERVAL 6 DAY),
              (%(alice)s,  5, 10, UTC_TIMESTAMP() - INTERVAL 2 DAY),
              (%(admin)s,  5, 20, UTC_TIMESTAMP() - INTERVAL 2 DAY),
              (%(alice)s,  1, 50, UTC_TIMESTAMP() - INTERVAL 8 DAY),
              (%(admin)s,  1, 50, UTC_TIMESTAMP() - INTERVAL 8 DAY),
              (%(legacy)s, 1, 50, UTC_TIMESTAMP() - INTERVAL 8 DAY)""")

    def trending(self):
        resp = self.client.get("/api/trending")
        self.assertEqual(resp.status_code, 200)
        return resp.get_json()["items"]

    def test_order_by_viewers_then_views_and_7_day_window(self):
        items = self.trending()
        self.assertEqual([m["movie_id"] for m in items], [3, 4, 5])
        self.assertEqual([(m["viewers"], m["views"]) for m in items], [(3, 3), (2, 4), (2, 2)])

    def test_hidden_movies_left_out_for_that_user_only(self):
        self.insert("INSERT INTO hidden_movies (user_id, movie_id) VALUES (%(alice)s, 3)")
        self.login()
        self.assertEqual([m["movie_id"] for m in self.trending()], [4, 5])
        other = self.app.test_client()
        self.assertEqual([m["movie_id"] for m in other.get("/api/trending").get_json()["items"]],
                         [3, 4, 5])

    def test_row_on_landing_page(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Trending This Week", html)
        self.assertLess(html.index("Trending This Week"), html.index("Comedy Five"))

    def test_no_recent_views_means_no_row(self):
        support.execute_checked(self.conn, "DELETE FROM view_events")
        self.conn.commit()
        self.assertEqual(self.trending(), [])
        self.assertNotIn("Trending This Week", self.client.get("/").get_data(as_text=True))


class TopRatedByGenreTest(ChartsTestCase):
    def setUp(self):
        super().setUp()
        # Ratings (at least 3 needed): movie 3 avg 4.5 (3 ratings), movie 4 avg 4.5 (4 ratings,
        # wins the tie), movie 5 avg 5.0 but only 2 ratings, movie 1 avg 3.0 (Comedy + Drama).
        self.insert("""
            INSERT INTO ratings (user_id, movie_id, score) VALUES
              (%(alice)s, 3, 4.5), (%(admin)s, 3, 4.5), (%(legacy)s, 3, 4.5),
              (%(alice)s, 4, 5.0), (%(admin)s, 4, 4.0), (%(legacy)s, 4, 4.5), (%(ml_user_1)s, 4, 4.5),
              (%(alice)s, 5, 5.0), (%(admin)s, 5, 5.0),
              (%(alice)s, 1, 3.0), (%(admin)s, 1, 3.0), (%(legacy)s, 1, 3.0)""")

    def api(self):
        resp = self.client.get("/api/top-rated")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual((body["min_ratings"], body["per_genre"]), (3, browse.TOP_PER_GENRE))
        return {g["genre"]: g["movies"] for g in body["genres"]}

    def test_ranked_within_each_genre_with_minimum_ratings(self):
        genres = self.api()
        self.assertEqual(set(genres), {"Comedy", "Drama"})            # genres without rated movies are skipped
        comedy = genres["Comedy"]
        self.assertEqual([m["movie_id"] for m in comedy], [4, 3, 1])  # 5 has only 2 ratings
        self.assertEqual([m["rank"] for m in comedy], [1, 2, 3])
        self.assertEqual([(m["avg_score"], m["rating_count"]) for m in comedy], [(4.5, 4), (4.5, 3), (3.0, 3)])
        self.assertEqual([m["movie_id"] for m in genres["Drama"]], [1])

    def test_per_genre_limit(self):
        with self.app.app_context():
            rows = browse.load_top_rated_by_genre(per_genre=1)
        self.assertEqual({r["title"]: [m["movie_id"] for m in r["movies"]] for r in rows},
                         {"Top Rated Comedy": [4], "Top Rated Drama": [1]})

    def test_hidden_movie_is_skipped_and_next_moves_up(self):
        self.insert("INSERT INTO hidden_movies (user_id, movie_id) VALUES (%(alice)s, 4)")
        self.login()
        self.assertEqual([m["movie_id"] for m in self.api()["Comedy"]], [3, 1])

    def test_page_and_nav_link(self):
        resp = self.client.get("/top-rated")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        for needle in ("Top rated by genre", "Top Rated Comedy", "Top Rated Drama", "Comedy Four",
                       "at least 3 ratings"):
            self.assertIn(needle, html)
        self.assertNotIn("Comedy Five", html)
        self.assertIn('href="/top-rated"', self.client.get("/").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
