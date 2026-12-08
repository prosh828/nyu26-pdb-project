-- Adds the 'co_watch' strategy ("Because you watched X") to an EXISTING database.
-- db/init/01_schema.sql already has it, so a fresh volume (down -v, up -d) needs
-- nothing; run this only to keep the data you have:
--   docker compose -f env/docker-compose.yml exec -T db mysql -urecco -preccopass recco < db/migrations/001_co_watch_strategy.sql
-- Safe to run twice.
ALTER TABLE recommendations
    DROP CHECK rec_strategy_chk,
    DROP CHECK rec_seed_strategy_chk,
    ADD CONSTRAINT rec_strategy_chk
        CHECK (strategy IN ('popular', 'genre', 'item_cf', 'co_watch')),
    ADD CONSTRAINT rec_seed_strategy_chk
        CHECK ((strategy IN ('item_cf', 'co_watch')) = (seed_movie_id IS NOT NULL));
