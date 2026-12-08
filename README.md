# Recco — Movie Recommendation System

[English](#english) | [한국어](#한국어)

## English

NYU CS-GY 6083 (Fall 2026) team project · Jonghyun Jeong, Seho Kim, Harry Song

A movie recommendation web application built on Flask (Python 3.12) and MySQL 8.0.

> 🤖 **If you use an AI agent (Claude Code, Codex, Cursor, etc.)**
> The project settings, schema, rules, and how to run and verify the project are documented in [`AGENTS.md`](AGENTS.md).
> Agents are set up to read this file before they start working (for Claude Code, [`CLAUDE.md`](CLAUDE.md) imports `AGENTS.md`).
> When settings or rules change, **please update `AGENTS.md` in the same commit**. Put personal notes in `CLAUDE.local.md` (excluded from git).

---

## Setting Up the Development Environment

All team members use the same environment through Docker (MySQL 8.0, Python 3.12, identical library versions).

### 1. Prerequisites

- Install and start [Docker Desktop](https://www.docker.com/products/docker-desktop/) (works on Windows / macOS / Linux)
- Git

### 2. Configuration before the first run (env)

```bash
git clone https://github.com/prosh828/nyu26-pdb-project.git
cd nyu26-pdb-project
cp env/.env.example env/.env        # Windows: copy env\.env.example env\.env
```

Open `env/.env` and **put your TMDB API key after `TMDB_API_KEY=`** (for movie posters).

1. Sign up at https://www.themoviedb.org and get an API key at [Settings → API](https://www.themoviedb.org/settings/api) (free, non-commercial use)
2. Copy the **API Key** (32 characters, v3) and paste it after `TMDB_API_KEY=`

- The app runs without a key, but without posters. You can add the key later and fill in the posters with `docker compose -f env/docker-compose.yml run --rm posters`.
- `env/.env` is not committed to git (.gitignore). **Do not commit the key or paste it into chats or PRs.**
- Leave the other values (ports, passwords, etc.) at their defaults.

### 3. Run

```bash
docker compose -f env/docker-compose.yml up -d --build
```

> The Docker configuration files are in `env/`, so run the command **from the repository root** with `-f env/docker-compose.yml`.
> If adding it every time is tedious, run `export COMPOSE_FILE=env/docker-compose.yml` (Windows PowerShell: `$env:COMPOSE_FILE="env/docker-compose.yml"`) once, and then plain `docker compose ...` is enough.

This single command handles all of the following automatically.

- Creates the MySQL 8.0 container and applies the schema in `db/init/` (10 tables) and the sample data
- **Automatically downloads and imports MovieLens `ml-latest-small`** (`loader` container, first run only, about 10 seconds)
- Builds and starts the Flask app image (it starts after the import has finished)
- **Fills in the TMDB poster URLs** (`posters` container, in the background, about 4–5 minutes on the first run). The app does not wait for it and comes up right away; posters appear as they are filled in. Progress: `docker compose -f env/docker-compose.yml logs -f posters`
- Creates demo accounts (password = username): `admin` (administrator), `alice`, `bob`, `carol`, `david`, `eve`, `frank`
  - If there is no sample data (when `02_sample_data.sql` has been removed), the app creates an administrator from the `ADMIN_*` values in `env/.env` (default `admin` / `admin1234`).

The first run takes about 1–2 minutes for image downloads and DB initialization. Without an internet connection, the app starts with the sample data only (no MovieLens), and you can import MovieLens later with `docker compose -f env/docker-compose.yml run --rm loader`. Everything is ready when `recco-db` shows `healthy` in `docker compose -f env/docker-compose.yml ps`.

### 4. Access

| Service | Address | Notes |
|---|---|---|
| Flask app | http://localhost:5001 | Check the DB connection and the table list at `/health` |
| Adminer (DB GUI) | http://localhost:8081 | Server `db`, user `recco`, password `reccopass`, DB `recco` |
| Direct MySQL access | `localhost:3307` | DBeaver, MySQL Workbench, etc. |

### 5. Data that gets loaded

| | Sample data (`db/init/02_sample_data.sql`) | MovieLens (`db/import/movielens.sql`) |
|---|---|---|
| Movies | 20 movies (`movie_id` 1–20) | about 9,700 movies (`movie_id` = MovieLens movieId + 1000) |
| Users | 7 demo accounts (`user_id` 1–7) | 610 users who left ratings (`ml_user_N`, `user_id` = userId + 1000, **cannot log in**) |
| Ratings | 56 | about 100,000 (1996–2018) |

- 19 of the 20 sample movies are also in MovieLens and are merged into the same movie (matched by `tmdb_id`; the MovieLens genres are added).
- Titles are split, for example `Matrix, The (1999)` becomes the title `The Matrix` plus the year `1999`. The 5 pairs of duplicate movies with the same title and year are merged into one.
- `poster_url` and any empty `runtime` are filled in from TMDB (image files are not stored, only `https://image.tmdb.org/...` URLs). Movies that TMDB does not have stay empty.
- When posters are shown on a page, the TMDB terms of use require the site to display the sentence "This product uses the TMDB API but is not endorsed or certified by TMDB."
- **If you want to use only the sample data** (for example, to compare the `sql/04_test_queries.sql` results with Part 2): put `LOAD_MOVIELENS=false` in `env/.env` and run `docker compose -f env/docker-compose.yml down -v && docker compose -f env/docker-compose.yml up -d`.

### 6. Changing settings (optional)

After changing values in `env/.env`, the containers must be recreated for the change to take effect:

```bash
docker compose -f env/docker-compose.yml up -d
```

---

## Common Commands

```bash
docker compose -f env/docker-compose.yml ps                 # Check status
docker compose -f env/docker-compose.yml logs -f app        # View the app log
docker compose -f env/docker-compose.yml exec db mysql -urecco -preccopass recco   # MySQL console
docker compose -f env/docker-compose.yml down               # Stop (keeps the data)
docker compose -f env/docker-compose.yml down -v            # Stop + completely reset the DB
docker compose -f env/docker-compose.yml up -d --build      # Rebuild after changing requirements.txt

# Re-run the MovieLens import (skipped if it is already there)
docker compose -f env/docker-compose.yml run --rm loader

# Re-run the poster URL fill (only looks up movies that are still empty)
docker compose -f env/docker-compose.yml run --rm posters

# Run the Part 2 test queries (on a DB freshly started with LOAD_MOVIELENS=false; the 3 EXPECTED ERRORs are intentional)
docker compose -f env/docker-compose.yml exec -T db mysql -urecco -preccopass --force -t recco < sql/04_test_queries.sql
```

## Team Working Rules

- **Schema changes** are made only through the SQL files in `db/init/` and are committed. The init scripts run only when the DB is empty, so after pulling a commit that changes the schema, re-apply it with `docker compose -f env/docker-compose.yml down -v && docker compose -f env/docker-compose.yml up -d`.
- The files run in file-name order, so add new ones with a number, such as `03_views.sql`.
- The schema and sample data in `db/init/` and the queries in `sql/` were copied from `part2/sql/`. From now on, edit the files at the repository root and leave `part2/` as it is, as the record of what was submitted.
- The `app/` code is mounted into the container, so it reloads automatically when you save.
- MovieLens is downloaded automatically (kept in a Docker volume, not committed to git). To use a CSV you downloaded yourself, put it in `data/ml-latest-small/` (see `data/README.md`).
- To change the import rules (title clean-up, duplicate merging, ID mapping), edit `db/import/movielens.sql` and then bring the stack up again with `down -v`.
- All times are stored in UTC.

## Project Structure

```
.
├── AGENTS.md              # Project context for AI agents (imported by CLAUDE.md)
├── CLAUDE.md
├── env/                   # Docker environment settings
│   ├── docker-compose.yml # db / app / adminer service definitions
│   └── .env.example       # Example for overriding settings (cp to env/.env, optional)
├── app/                   # Flask application
│   ├── Dockerfile
│   ├── requirements.txt
│   └── recco/
│       ├── __init__.py    # App creation, routes, CLI commands
│       ├── db.py          # PyMySQL connection
│       ├── movielens.py   # MovieLens download and import (`flask import-movielens`)
│       ├── tmdb.py        # Fills in TMDB poster URLs (`flask fetch-posters`)
│       └── templates/
├── db/init/               # SQL applied automatically on the container's first start
│   ├── 01_schema.sql      # 10 tables, keys, constraints, indexes
│   └── 02_sample_data.sql # Sample data (including demo accounts)
├── sql/                   # SQL you run by hand
│   ├── 03_queries.sql     # The 11 queries the app will send (%(name)s placeholders, for reference)
│   └── 04_test_queries.sql# The same queries with concrete values (for testing)
├── db/import/
│   └── movielens.sql      # MovieLens CSV → tables (run by the loader container)
├── db/migrations/         # ALTERs for an existing DB volume (alternative to down -v)
├── docs/
│   └── item-to-item.md    # co-like / co-watch recommendations, cosine similarity (for the report)
├── data/                  # Where to put a MovieLens CSV you downloaded yourself (optional, git-ignored)
└── part2/                 # Part 2 relational design materials (diagrams, report, submission)
```

## Troubleshooting

- **`port is already allocated`**: Another program is using that port. Change `DB_HOST_PORT`, `APP_HOST_PORT` or `ADMINER_HOST_PORT` in `env/.env`.
- **Why 5001 instead of 5000?**: On macOS, the AirPlay Receiver (ControlCenter) uses port 5000. The port inside the container stays 5000; only the host side is mapped to 5001.
- **I changed the schema but nothing changed**: Run `docker compose -f env/docker-compose.yml down -v` and bring the stack up again.
- **`no configuration file provided`**: Make sure you ran the command from the repository root with `-f env/docker-compose.yml`.
- **The app keeps restarting**: Check the error with `docker compose -f env/docker-compose.yml logs app`.

---

## 한국어

NYU CS-GY 6083 (Fall 2026) 팀 프로젝트 · Jonghyun Jeong, Seho Kim, Harry Song

Flask(Python 3.12) + MySQL 8.0 기반 영화 추천 웹 애플리케이션입니다.

> 🤖 **AI 에이전트(Claude Code, Codex, Cursor 등)를 쓰는 경우**
> 프로젝트 설정·스키마·규칙·실행/검증 방법을 [`AGENTS.md`](AGENTS.md) 에 정리해 두었습니다.
> 에이전트가 작업 전에 이 파일을 읽도록 되어 있습니다 (Claude Code 는 [`CLAUDE.md`](CLAUDE.md) 가 `AGENTS.md` 를 불러옵니다).
> 설정이나 규칙이 바뀌면 **`AGENTS.md` 도 같은 커밋에서 함께 수정**해 주세요. 개인용 메모는 `CLAUDE.local.md` 에 (git 제외).

---

## 개발 환경 구축

모든 팀원이 Docker로 같은 환경(MySQL 8.0, Python 3.12, 같은 라이브러리 버전)을 사용합니다.

### 1. 사전 준비

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) 설치 후 실행 (Windows / macOS / Linux 모두 가능)
- Git

### 2. 실행 전 설정 (env)

```bash
git clone https://github.com/prosh828/nyu26-pdb-project.git
cd nyu26-pdb-project
cp env/.env.example env/.env        # Windows: copy env\.env.example env\.env
```

`env/.env` 를 열어 **`TMDB_API_KEY=` 에 TMDB API 키를 넣습니다** (영화 포스터용).

1. https://www.themoviedb.org 가입 → [Settings → API](https://www.themoviedb.org/settings/api) 에서 API 키 발급 (무료, 비상업용)
2. **API Key** (32자, v3) 값을 복사해서 `TMDB_API_KEY=` 뒤에 붙여 넣기

- 키가 없어도 실행은 되지만, 포스터 없이 동작합니다. 나중에 키를 넣고 `docker compose -f env/docker-compose.yml run --rm posters` 로 채울 수 있습니다.
- `env/.env` 는 git 에 올라가지 않습니다 (.gitignore). **키를 커밋하거나 채팅·PR 에 붙여 넣지 마세요.**
- 다른 값(포트, 비밀번호 등)은 기본값 그대로 두면 됩니다.

### 3. 실행

```bash
docker compose -f env/docker-compose.yml up -d --build
```

> Docker 설정 파일은 `env/` 에 있으므로 **레포 루트에서** `-f env/docker-compose.yml` 을 붙여 실행합니다.
> 매번 붙이기 번거로우면 `export COMPOSE_FILE=env/docker-compose.yml` (Windows PowerShell: `$env:COMPOSE_FILE="env/docker-compose.yml"`) 후 `docker compose ...` 만 써도 됩니다.

이 명령 하나로 아래가 모두 자동으로 처리됩니다.

- MySQL 8.0 컨테이너 생성, `db/init/` 스키마(테이블 10개)와 샘플 데이터 적용
- **MovieLens `ml-latest-small` 자동 다운로드 및 import** (`loader` 컨테이너, 처음 한 번만, 약 10초)
- Flask 앱 이미지 빌드 및 실행 (import 가 끝난 뒤 시작)
- **TMDB 포스터 URL 채우기** (`posters` 컨테이너, 백그라운드, 처음 한 번 약 4~5분). 앱은 기다리지 않고 바로 뜨며, 포스터는 채워지는 대로 생깁니다. 진행 상황: `docker compose -f env/docker-compose.yml logs -f posters`
- 데모 계정 생성 (비밀번호 = 아이디): `admin` (관리자), `alice`, `bob`, `carol`, `david`, `eve`, `frank`
  - 샘플 데이터가 없을 때(`02_sample_data.sql` 을 지운 경우)는 앱이 `env/.env` 의 `ADMIN_*` 값(기본 `admin` / `admin1234`)으로 관리자를 만듭니다.

처음에는 이미지 다운로드와 DB 초기화로 1~2분 정도 걸립니다. 인터넷이 안 되면 MovieLens 없이 샘플 데이터만으로 앱이 뜨고, 나중에 `docker compose -f env/docker-compose.yml run --rm loader` 로 다시 넣을 수 있습니다. `docker compose -f env/docker-compose.yml ps` 에서 `recco-db` 가 `healthy` 이면 준비된 것입니다.

### 4. 접속

| 서비스 | 주소 | 비고 |
|---|---|---|
| Flask 앱 | http://localhost:5001 | `/health` 에서 DB 연결과 테이블 목록 확인 |
| Adminer (DB GUI) | http://localhost:8081 | 서버 `db`, 사용자 `recco`, 비밀번호 `reccopass`, DB `recco` |
| MySQL 직접 접속 | `localhost:3307` | DBeaver, MySQL Workbench 등 |

### 5. 들어가는 데이터

| | 샘플 데이터 (`db/init/02_sample_data.sql`) | MovieLens (`db/import/movielens.sql`) |
|---|---|---|
| 영화 | 20편 (`movie_id` 1~20) | 약 9,700편 (`movie_id` = MovieLens movieId + 1000) |
| 사용자 | 데모 계정 7명 (`user_id` 1~7) | 평점을 남긴 610명 (`ml_user_N`, `user_id` = userId + 1000, **로그인 불가**) |
| 평점 | 56개 | 약 10만 개 (1996~2018) |

- 샘플 영화 20편 중 19편은 MovieLens 에도 있어서 같은 영화로 합쳐집니다 (`tmdb_id` 로 매칭, 장르는 MovieLens 것이 추가됨).
- 제목은 `Matrix, The (1999)` → 제목 `The Matrix` + 연도 `1999` 로 나눠 저장합니다. 제목·연도가 같은 중복 영화 5쌍은 하나로 합칩니다.
- `poster_url` 과 비어 있는 `runtime` 은 TMDB 에서 채웁니다 (이미지 파일은 저장하지 않고 `https://image.tmdb.org/...` URL 만 저장). TMDB 에 없는 영화는 비어 있습니다.
- 포스터를 화면에 쓸 때는 TMDB 이용 조건에 따라 "This product uses the TMDB API but is not endorsed or certified by TMDB." 문구를 사이트에 표시해야 합니다.
- **샘플 데이터만 쓰고 싶을 때** (예: `sql/04_test_queries.sql` 결과를 Part 2 와 비교): `env/.env` 에 `LOAD_MOVIELENS=false` 를 넣고 `docker compose -f env/docker-compose.yml down -v && docker compose -f env/docker-compose.yml up -d`.

### 6. 설정 변경 (선택)

`env/.env` 값을 바꾼 뒤에는 컨테이너를 다시 만들어야 반영됩니다:

```bash
docker compose -f env/docker-compose.yml up -d
```

---

## 자주 쓰는 명령

```bash
docker compose -f env/docker-compose.yml ps                 # 상태 확인
docker compose -f env/docker-compose.yml logs -f app        # 앱 로그 보기
docker compose -f env/docker-compose.yml exec db mysql -urecco -preccopass recco   # MySQL 콘솔
docker compose -f env/docker-compose.yml down               # 중지 (데이터 유지)
docker compose -f env/docker-compose.yml down -v            # 중지 + DB 완전 초기화
docker compose -f env/docker-compose.yml up -d --build      # requirements.txt 변경 후 재빌드

# MovieLens import 다시 실행 (이미 들어 있으면 건너뜀)
docker compose -f env/docker-compose.yml run --rm loader

# 포스터 URL 채우기 다시 실행 (비어 있는 영화만 조회)
docker compose -f env/docker-compose.yml run --rm posters

# Part 2 테스트 쿼리 실행 (LOAD_MOVIELENS=false 로 새로 띄운 DB 에서, EXPECTED ERROR 3개는 의도된 것)
docker compose -f env/docker-compose.yml exec -T db mysql -urecco -preccopass --force -t recco < sql/04_test_queries.sql
```

## 팀 작업 규칙

- **스키마 변경**은 `db/init/` 의 SQL 파일로만 하고 커밋합니다. init 스크립트는 DB가 비어 있을 때만 실행되므로, 스키마가 바뀐 커밋을 pull 한 뒤에는 `docker compose -f env/docker-compose.yml down -v && docker compose -f env/docker-compose.yml up -d` 로 다시 적용합니다.
- 파일 이름 순서대로 실행되니 `03_views.sql` 처럼 번호를 붙여 추가합니다.
- `db/init/` 의 스키마·샘플 데이터와 `sql/` 의 쿼리는 `part2/sql/` 에서 복사해 온 것입니다. 이제부터는 루트 쪽 파일을 고치고, `part2/` 는 제출 당시 기록으로 그대로 둡니다.
- `app/` 코드는 컨테이너에 마운트되어 있어 저장하면 자동 리로드됩니다.
- MovieLens 는 자동으로 내려받습니다 (Docker 볼륨에 보관, git 에는 올리지 않음). 직접 받은 CSV 를 쓰려면 `data/ml-latest-small/` 에 넣으세요 (`data/README.md` 참고).
- import 규칙(제목 정리, 중복 병합, ID 매핑)을 바꾸려면 `db/import/movielens.sql` 을 고친 뒤 `down -v` 로 다시 띄웁니다.
- 모든 시간은 UTC로 저장됩니다.

## 프로젝트 구조

```
.
├── AGENTS.md              # AI 에이전트용 프로젝트 컨텍스트 (CLAUDE.md 가 불러옴)
├── CLAUDE.md
├── env/                   # Docker 환경 설정
│   ├── docker-compose.yml # db / app / adminer 서비스 정의
│   └── .env.example       # 설정 덮어쓰기용 예시 (cp 해서 env/.env 로, 선택)
├── app/                   # Flask 애플리케이션
│   ├── Dockerfile
│   ├── requirements.txt
│   └── recco/
│       ├── __init__.py    # 앱 생성, 라우트, CLI 명령
│       ├── db.py          # PyMySQL 연결
│       ├── movielens.py   # MovieLens 다운로드·import (`flask import-movielens`)
│       ├── tmdb.py        # TMDB 포스터 URL 채우기 (`flask fetch-posters`)
│       └── templates/
├── db/init/               # 컨테이너 최초 실행 시 자동 적용되는 SQL
│   ├── 01_schema.sql      # 테이블 10개, 키, 제약 조건, 인덱스
│   └── 02_sample_data.sql # 샘플 데이터 (데모 계정 포함)
├── sql/                   # 직접 실행하는 SQL
│   ├── 03_queries.sql     # 앱이 보낼 11개 쿼리 (%(name)s 플레이스홀더, 참고용)
│   └── 04_test_queries.sql# 같은 쿼리를 실제 값으로 (테스트용)
├── db/import/
│   └── movielens.sql      # MovieLens CSV → 테이블 (loader 컨테이너가 실행)
├── db/migrations/         # 기존 DB 볼륨에 적용하는 ALTER (down -v 대신)
├── docs/
│   └── item-to-item.md    # co-like / co-watch 추천, 코사인 유사도 설명 (보고서용, 영어)
├── data/                  # 직접 받은 MovieLens CSV 를 둘 곳 (선택, git 제외)
└── part2/                 # Part 2 관계형 DB 설계 참고 자료 (다이어그램, 보고서, 제출본)
```

## 문제 해결

- **`port is already allocated`**: 해당 포트를 쓰는 프로그램이 있습니다. `env/.env` 에서 `DB_HOST_PORT`, `APP_HOST_PORT`, `ADMINER_HOST_PORT` 를 바꾸세요.
- **왜 5000이 아니라 5001?**: macOS는 AirPlay 수신 모드(ControlCenter)가 5000 포트를 사용합니다. 컨테이너 내부 포트는 그대로 5000이고, 호스트 쪽만 5001로 매핑합니다.
- **스키마를 고쳤는데 반영이 안 됨**: `docker compose -f env/docker-compose.yml down -v` 후 다시 올리세요.
- **`no configuration file provided`**: 레포 루트에서 `-f env/docker-compose.yml` 을 붙였는지 확인하세요.
- **앱이 계속 재시작됨**: `docker compose -f env/docker-compose.yml logs app` 으로 에러를 확인하세요.
