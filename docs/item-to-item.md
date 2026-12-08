# Item-to-item recommendations: co-like and co-watch

"Because you liked X" and "Because you watched X" rows. Both are item-to-item
recommendations: they start from one movie X the user already knows and suggest
movies that the same people also liked or watched. The SQL is query (7) and queries
(8c)/(8d) in `sql/03_queries.sql`; the application code is `app/recco/recommend.py`.

| Flavour | `strategy` value | Row title | X ("seed") | A user "has" a movie when they… |
|---|---|---|---|---|
| co-like | `item_cf` | Because You Liked X | the user's 3 most recent movies rated 4.0+ | rated it 4.0 or higher |
| co-watch | `co_watch` | Because You Watched X | the user's 2 most recently watched movies | rated it at any score, or played it to at least 50% |

## 1. Similarity: cosine, not a raw count

For a seed X and a candidate Y, let

- `|X|` = users who have X,
- `|Y|` = users who have Y,
- `co` = users who have both.

The Part 2 design ranked candidates by `co` alone. Popular movies have many users, so they win
every list. For example, with The Matrix, Toy Story or Mad Max as X, the top results were always
The Shawshank Redemption, Forrest Gump and Pulp Fiction. The application now ranks by **cosine
similarity**, which divides by the size of both sets:

```
cosine(X, Y) = co / SQRT(|X| * |Y|)          -- 0 (nothing shared) .. 1 (same users)
```

Measured on the MovieLens data (co-like; at least 5 users in common):

| Seed X | Ranked by `co` (Part 2) | Ranked by cosine (now) |
|---|---|---|
| Toy Story | Shawshank Redemption, Forrest Gump, Star Wars IV | **Toy Story 2**, Star Wars IV, The Sixth Sense, Jurassic Park, The Lion King |
| Mad Max: Fury Road | Shawshank Redemption, Fight Club, WALL·E | **Deadpool, John Wick, District 9**, Star Wars VII |
| The Matrix | Pulp Fiction, Shawshank Redemption, Forrest Gump | Fight Club, Saving Private Ryan, Star Wars V and VI |

Rules shared by both flavours:

- **Minimum overlap.** A candidate needs at least `MIN_CO_USERS = 5` users in common with X
  (`HAVING COUNT(*) >= %(min_co)s`). Without it, a movie shared by one or two people can reach
  a cosine of 1.0 by chance.
- **The user is left out of every set.** So their own ratings do not count as evidence.
- **Stored values.** `score` is the cosine, rounded to 3 decimals. `rec_rank` follows cosine ↓,
  then `co` ↓, then title ↑.
- **Same exclusions as the other personal lists.** Movies the user rated, finished or hid are
  left out, and so is anything shown in a personal list in the last 24 hours.

## 2. Co-like vs. co-watch

The two flavours answer different questions and give visibly different lists.

| Seed X | co-like (both rated 4.0+) | co-watch (both rated or watched) |
|---|---|---|
| Toy Story | Toy Story 2, Star Wars IV, The Sixth Sense | Independence Day, Jurassic Park, Forrest Gump |
| Interstellar | The Imitation Game, Inception, The Dark Knight Rises | Inception, The Dark Knight Rises, Django Unchained |

- **co-like** is "people with the same taste". A movie that the fans of X watched but disliked
  does not count. In the tests, a movie that both of X's fans rated 2.0 is the top co-watch
  pick and never appears in co-like.
- **co-watch** is "people who watch the same things". It reaches more movies (any rating
  counts), but it mixes in movies people watched and did not like.

**Why a rating counts as "watched".** The Recco player writes `view_events`, but the MovieLens
data has ratings only (about 100,000 of them, against only tens of view events). Someone who
rated a movie has seen it, so co-watch uses "rated at any score **or** played to
`WATCHED_PROGRESS` = 50%". Without ratings, co-watch would be empty until the app had a large
viewing log. A play under 50% does not count: pressing play is not watching.

## 3. One table, told apart by the `strategy` flag

Both flavours are stored in `recommendations`, like the genre and popular lists. The
`strategy` column is the flag:

```sql
CONSTRAINT rec_strategy_chk CHECK (strategy IN ('popular', 'genre', 'item_cf', 'co_watch')),
-- a seed movie X exists exactly for the two item-to-item flavours
CONSTRAINT rec_seed_strategy_chk
    CHECK ((strategy IN ('item_cf', 'co_watch')) = (seed_movie_id IS NOT NULL)),
```

- **No new column.** `strategy` is already part of both list keys
  `(user_id, strategy, seed_key, generated_at, …)`. So a co-like list and a co-watch list for the
  same X in the same run never collide. A separate flag column would have to join those keys,
  and since it is NULL for genre/popular, it would need another `seed_key`-style generated
  column.
- **No seed-nominee (similarity) table.** One list takes 0.01–0.09 s to compute directly from
  `ratings` and `view_events` (section 5), so there is nothing worth caching. A precomputed
  `(seed, nominee, similarity)` table would be derived data that has to be refreshed whenever a
  rating changes. It would be worth adding only for a heavier model, such as matrix
  factorization; even then, the per-user lists would still go into `recommendations`, because
  `shown_at`, the 24-hour rule and query (9) all depend on it.
- **Why not matrix factorization.** The course grades the SQL and the database design, and
  "people who liked X also liked Y" is something both the page and the report can explain. On
  this data the cosine already gives good lists.

Existing databases get the new constraints from `db/migrations/001_co_watch_strategy.sql`
(the data is kept). A fresh volume gets them from `db/init/01_schema.sql`.

## 4. On the page

Rows on `/` and `/home`, in this order:

1. Recommended for You (genre)
2. Because You Liked X (co-like), one row per seed
3. Because You Watched X (co-watch), one row per seed
4. Trending You Haven't Seen (popular)

Rows are served in that order. Each served row stamps `shown_at`, and query (9a) drops any movie
already shown in another personal list within 24 hours. So a movie appears in at most one
personal row, whichever comes first.

Example from the tests:

- genre: 13, 12, 16
- co-like of X: 13, 12, 14 → shows **14** only
- co-watch of X: 17, 14, 16, 13, 12 → shows **17** only

## 5. Cost

Measured on the development database (about 100,900 ratings, 610 MovieLens users):

| Query | Time per seed |
|---|---|
| co-like (8c) | 0.01–0.03 s |
| co-watch (8d) | 0.07–0.09 s (it builds the rated ∪ watched set) |
| A full regeneration for one user (genre + popular + 3 co-like + 2 co-watch lists) | about 0.3 s |

## 6. Settings (`app/recco/recommend.py`)

| Constant | Value | Meaning |
|---|---|---|
| `SEEDS_PER_USER` | 3 | co-like rows per user (most recent movies rated `LIKED` = 4.0+) |
| `WATCH_SEEDS_PER_USER` | 2 | co-watch rows per user (most recently rated or watched movies) |
| `MIN_CO_USERS` | 5 | users that X and Y must share |
| `WATCHED_PROGRESS` | 50 | percent of a play that counts as "watched" |
| `LIST_SIZE` | 10 | movies stored per list |

`sql/04_test_queries.sql` keeps the Part 2 co-raters version of query (7)/(8c), so its results
still match the Part 2 record. Running it on the new schema gives the same output as on the
old one.
