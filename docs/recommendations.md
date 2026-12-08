# Recommendation logic

How Recco builds, stores, ranks and shows personal recommendations. This page describes
what the application does today. The SQL is queries (6), (8) and (9) of
`sql/03_queries.sql`; the application code is `app/recco/recommend.py`.

| Strategy | Row on the main page | Status |
|---|---|---|
| `genre` | Top Picks for You | built |
| `popular` | Trending This Week | built |
| `item_cf` | Because you liked X | not built yet |

## 1. Where the results live

Every list is stored in the `recommendations` table, one row per recommended movie.

| Column | Meaning |
|---|---|
| `user_id`, `strategy` | whose list, and which algorithm made it |
| `seed_movie_id` | the movie X of an `item_cf` list; NULL for `genre` and `popular` |
| `generated_at` | when the list was made; all rows of one list share it |
| `rec_rank` | position in the list, 1 = first |
| `score` | the value the list was sorted by (its meaning depends on the strategy, see 4) |
| `shown_at` | when the row was first displayed to the user; NULL until then |

A **list** is the set of rows with the same (`user_id`, `strategy`, `seed_movie_id`,
`generated_at`). Two UNIQUE constraints keep each list well-formed: a rank appears once per
list (`rec_list_rank_uq`) and a movie appears once per list (`rec_list_movie_uq`). Old lists are
kept, so the table is also a history of what each user was offered.

## 2. Genre list (`genre`, query 8a)

1. **Taste.** The user's three favourite genres (picked at sign-up) plus the genres of every
   movie they rated 4.0 or higher.
2. **Candidates.** Movies in at least one of those genres that have **at least
   `GENRE_MIN_RATINGS` ratings** (30, see below).
3. **Exclusions.** Movies the user already rated, finished (progress >= 90), hid, or was shown
   in a personal list (`genre` or `item_cf`) in the last 24 hours.
4. **Order.** Average rating, highest first; ties go to the movie with more ratings, then to
   the title. The top 10 are stored, and `score` is the average rating.

### Minimum number of ratings

An average of a few ratings is not reliable. With the Part 2 threshold of 3 ratings, a movie
rated 5, 5 and 4 (average 4.67) ranks above The Godfather (average 4.29 over 195 ratings), so
the top of every genre list was filled with obscure titles. The application therefore requires
**30 ratings** for a genre pick.

The numbers below were measured in December 2026 on the development database with the
MovieLens import (9,738 movies, 9,720 of them rated, about 100,900 ratings).

| Minimum ratings | Movies that qualify | alice's top 3 picks |
|---:|---:|---|
| 3 (Part 2) | 4,980 | The Long Goodbye (4.67, 3 ratings), Autumn Sonata (4.63, 4), Sophie Scholl (4.63, 4) |
| 10 | 2,270 | Secrets & Lies (4.59, 11), Guess Who's Coming to Dinner (4.55, 11), Paths of Glory (4.54, 12) |
| 20 | 1,297 | A Streetcar Named Desire (4.48, 20), The Shawshank Redemption (4.43, 317), Sunset Blvd. (4.33, 27) |
| **30 (used)** | **882** | The Shawshank Redemption (4.43, 317), Lawrence of Arabia (4.30, 45), The Godfather (4.29, 195) |
| 50 | 451 | The Shawshank Redemption (4.43, 317), The Godfather (4.29, 195), Fight Club (4.27, 218) |

Why 30:
- At 10, the leaders still have only 11 or 12 ratings.
- At 20, the first pick sits exactly on the threshold (20 ratings).
- At 30, the top picks have 45 to 317 ratings each.
- Going to 50 changes the top picks little, but halves the candidates.

With 882 candidates, every checked account (alice, frank, prosh) still gets a full list of 10.

- The threshold is the parameter `%(min_ratings)s` in queries (6) and (8a). The application
  passes `GENRE_MIN_RATINGS = 30` (`app/recco/recommend.py`).
- `sql/04_test_queries.sql` still uses 3, so its results match the Part 2 record
  (`part2/results/test_results.txt`). Query (5), the public "top-rated per genre" chart, also
  keeps 3.
- In a database started with sample data only (`LOAD_MOVIELENS=false`), no movie has 30
  ratings, so the genre list is empty there. Use the MovieLens import for a demo.

## 3. Popular list (`popular`, query 8b)

1. **Trending.** Movies watched in the last 7 days (query 4), ordered by the number of distinct
   viewers, then the number of view events, then the title.
2. **Exclusions.** Movies the user already rated, finished or hid. There is no 24-hour rule:
   this list is a chart, so a movie may also appear in the user's genre list.
3. The top 10 are stored; `score` is the number of distinct viewers.

If nobody watched anything in the last 7 days, the new list is empty and the main page shows
no Trending row (see 5). An older chart is never shown under "This Week".

## 4. How ranking works when there are several strategies

**Lists are never merged, so a popular movie and a genre movie are never ranked against each
other.**

- `rec_rank` is a position **inside one list**. Every list starts at rank 1:
  `ROW_NUMBER() OVER (ORDER BY ...)` numbers the rows of one INSERT only, and the UNIQUE key
  `(user_id, strategy, seed_key, generated_at, rec_rank)` contains the strategy. So the same
  user has a genre rank 1 and a popular rank 1, and so on.
- Each strategy has its own sort order:

  | Strategy | Sort order (gives `rec_rank`) | `score` |
  |---|---|---|
  | `genre` | average rating ↓, number of ratings ↓, title ↑ | average rating (0.5-5.0) |
  | `popular` | distinct viewers (7 days) ↓, view events ↓, title ↑ | distinct viewers |
  | `item_cf` (planned) | co-raters ↓, their average ↓, title ↑ | co-raters |

- The scores have different units (stars vs. people), so they cannot be compared or summed.
  That is why each list is shown as its own row instead of as one combined ranking.
- The title is the last tie-breaker, so a list's order is fully determined and repeatable.
- On the main page the rows appear in a fixed order: Continue Watching, Top Picks for You
  (genre), Trending This Week (popular), then the public rows. Within a row, cards follow
  `rec_rank`.
- Rules that work across lists:
  - The 24-hour rule: a movie shown in one personal list is held back from the others.
  - When serving a list, query (9a) drops anything the user rated, hid or finished after the
    list was generated.

  A dropped movie leaves a gap, and the remaining cards keep their stored order; ranks are
  not renumbered.

## 5. When lists are made and shown

| Event | What happens |
|---|---|
| A signed-in user opens `/` | For each strategy whose newest list is missing or older than 24 hours, a new list is generated (query 8). If the new list is empty, that row is hidden. Otherwise the newest list is shown (query 9a), and exactly the displayed rows get `shown_at` (query 9b), once. |
| The user refreshes `/` within 24 hours | The same list is shown. `shown_at` keeps its first value, so the 24-hour window is not extended. |
| An admin presses "Regenerate" on `/admin/recommendations` | New lists for all app users or for one user, in one transaction per user. MovieLens accounts, which cannot log in, are skipped. |
| An admin previews a user's lists | Query (9a) without (9b): nothing is marked as shown. |

One regeneration run is one transaction per user. It locks the user's row
(`SELECT ... FOR UPDATE`) and takes `generated_at` from the database clock. A second run in the
same second waits for the next second, so the two lists cannot collide on the list key.
