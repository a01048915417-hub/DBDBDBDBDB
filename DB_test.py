import sqlite3
from datetime import datetime
from typing import List, Tuple

DB_file = "run.db"  # DB파일

def get_conn():
    conn = sqlite3.connect(DB_file) # DB파일 연결 및 생성
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db(): # 프로그램 실행시 한번 호출하여 테이블과 인덱스를 생성
    conn = get_conn()
    cur = conn.cursor()

    # 팀 단위로 기록을 관리하기 위해 users 테이블 생성
    # team_name    : 실제 랭킹에 표시될 팀 이름 (동명이인 문제를 막기 위해 PRIMARY KEY)
    # manager_name : 팀을 대표하는 감독(대표 유저)의 이름과 비밀번호 역할
    # created_at   : 팀이 처음 등록된 시각
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            team_name    TEXT PRIMARY KEY,
            manager_name TEXT NOT NULL,
            created_at   TEXT NOT NULL
        );
        """
    )

    # 각 게임 세션(한 번의 플레이)을 기록하는 테이블 생성
    # team_name    : users 테이블의 팀 이름을 참조 (문자열 FK)
    # started_at   : 세션 시작 시각
    # completed_at : 세션 종료 시각
    # total_score  : 메인 서버에서 계산하여 한 번만 전달받는 최종 점수
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            session_id      INTEGER PRIMARY KEY AUTOINCREMENT,
            team_name       TEXT NOT NULL,
            started_at      TEXT NOT NULL,
            completed_at    TEXT,
            total_score     INTEGER DEFAULT 0,
            FOREIGN KEY (team_name) REFERENCES users(team_name) ON DELETE CASCADE
        );
        """
    )

    # 각 팀의 최고 점수를 저장하기 위한 명예의 전당 테이블 생성
    # team_name        : users(팀) 테이블의 기본키를 참조하고 각 팀당 1행만 존재하게 함!
    # best_total_score : 해당 팀이 기록한 최고 누적 점수
    # (어느 세션에서 몇 시에 세웠는지는 현재 시스템 요구사항상 필요 없으므로 저장하지 않음)
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS hall_of_fame (
            team_name        TEXT PRIMARY KEY,
            best_total_score INTEGER NOT NULL,
            FOREIGN KEY (team_name) REFERENCES users(team_name) ON DELETE CASCADE
        );
        """
    )

    # sessions 테이블에서 team_name으로 자주 조회/정렬하므로 검색 속도를 올리기 위해 인덱스를 추가함!
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sessions_team ON sessions(team_name);")

    conn.commit()
    conn.close()

# 팀 이름과 감독 이름을 함께 입력받아서 팀(유저)을 식별/생성하는 함수
# 메인 파일(서버)에서는 login(team_name, manager_name) 형태로 호출하면 됨.
# manager_name은 비밀번호 역할을 하므로, 이미 등록된 팀이라면 반드시 동일해야함
def login(team_name: str, manager_name: str) -> str:
    team_name = team_name.strip()
    manager_name = manager_name.strip()

    if not team_name:
        raise ValueError("팀 이름은 비어 있을 수 없습니다.")
    if not manager_name:
        raise ValueError("감독 이름은 비어 있을 수 없습니다.")

    conn = get_conn()
    cur = conn.cursor()

    # 이미 등록된 팀인지 팀 이름을 기준으로 확인함 (동명이인 문제 해결)
    cur.execute("SELECT manager_name FROM users WHERE team_name = ?;", (team_name,))
    row = cur.fetchone()

    if row:
        # 기존에 같은 팀 이름이 있으면 비밀번호(감독 이름)를 확인함
        if row["manager_name"] != manager_name:
            conn.close()
            raise ValueError("감독 이름이 일치하지 않습니다. (비밀번호 오류)")
        # 비밀번호까지 일치하면 해당 팀 이름을 그대로 반환
        conn.close()
        return team_name
    else:
        # 처음 등록되는 팀이면 팀 이름 + 감독 이름을 함께 저장!
        now = datetime.now().isoformat(timespec="seconds")
        cur.execute(
            "INSERT INTO users(team_name, manager_name, created_at) VALUES (?, ?, ?);",
            (team_name, manager_name, now),
        )
        conn.commit()
        conn.close()
        return team_name

# 세션을 시작하고 session_id를 반환 하는 함수
# 시도 횟수(n_attempts)는 DB에서 관리하지 않고 메인 서버 로직에서만 관리함.
def start_session(team_name: str) -> int:
    team_name = team_name.strip()
    if not team_name:
        raise ValueError("팀 이름은 비어 있을 수 없습니다.")

    conn = get_conn()
    cur = conn.cursor()

    # 세션 시작 전에 해당 팀이 실제로 존재하는지 한 번 더 확인해 줌 (안전장치)
    cur.execute("SELECT 1 FROM users WHERE team_name = ?;", (team_name,))
    if not cur.fetchone():
        conn.close()
        raise ValueError("존재하지 않는 팀입니다. 먼저 팀을 등록해야 합니다.")

    now = datetime.now().isoformat(timespec="seconds")
    cur.execute(
        """
        INSERT INTO sessions(team_name, started_at)
        VALUES (?, ?);
        """,
        (team_name, now),
    )
    session_id = cur.lastrowid

    conn.commit()
    conn.close()
    return session_id


# 메인 파일에서 모든 시도 점수를 합산한 "최종 점수"만 DB에 저장하는 함수
def save_total_score(session_id: int, final_score: int) -> int:

    conn = get_conn()
    cur = conn.cursor()

    # 세션이 실제로 존재하는지 먼저 확인
    cur.execute("SELECT team_name FROM sessions WHERE session_id = ?;", (session_id,))
    s = cur.fetchone()
    if not s:
        conn.close()
        raise ValueError("세션이 존재하지 않습니다.")

    team_name = s["team_name"]
    now = datetime.now().isoformat(timespec="seconds")

    # 1) 세션 테이블에 최종 점수와 완료 시각을 반영함
    cur.execute(
        """
        UPDATE sessions
        SET completed_at = ?, total_score = ?
        WHERE session_id = ?;
        """,
        (now, final_score, session_id),
    )

    # 2) 명예의 전당(hall_of_fame)에 최고 점수를 UPSERT 방식으로 갱신
    cur.execute(
        """
        INSERT INTO hall_of_fame(team_name, best_total_score)
        VALUES(?, ?)
        ON CONFLICT(team_name) DO UPDATE SET
            best_total_score = CASE
                WHEN excluded.best_total_score > hall_of_fame.best_total_score
                THEN excluded.best_total_score
                ELSE hall_of_fame.best_total_score
            END;
        """,
        (team_name, final_score),
    )

    conn.commit()
    conn.close()
    return final_score

# 메인 서버에서 계산이 끝난 final_score만 전달 받아 session_id에 저장하는 함수
def finalize_session(session_id: int, final_score: int) -> int:
    return save_total_score(session_id, final_score)


# 랭킹을 조회 해주는 함수이고 mode가 recent면 최근 완료된 세션 점수이고 best이면 최고 점수임
def get_ranking(limit: int = 10, mode: str = "best") -> List[Tuple[int, str, int]]:
    conn = get_conn()
    cur = conn.cursor()

    if mode == "recent":
        # 각 팀의 가장 최근 완료된 세션을 기준으로 랭킹을 계산함!
        cur.execute(
            """
            SELECT u.team_name, s.total_score
            FROM users u
            JOIN (
                SELECT s1.team_name, s1.total_score, s1.completed_at
                FROM sessions s1
                JOIN (
                    SELECT team_name, MAX(completed_at) AS m
                    FROM sessions
                    WHERE completed_at IS NOT NULL
                    GROUP BY team_name
                ) t ON s1.team_name = t.team_name AND s1.completed_at = t.m
            ) s ON u.team_name = s.team_name
            ORDER BY s.total_score DESC, s.completed_at DESC, u.team_name ASC
            LIMIT ?;
            """,
            (limit,),
        )
    else:
        # 명예의 전당 기준(최고 점수 기준) 랭킹!
        cur.execute(
            """
            SELECT u.team_name, h.best_total_score AS total_score
            FROM hall_of_fame h
            JOIN users u ON u.team_name = h.team_name
            ORDER BY h.best_total_score DESC, u.team_name ASC
            LIMIT ?;
            """,
            (limit,),
        )

    rows = cur.fetchall()
    conn.close()

    ranking: List[Tuple[int, str, int]] = []
    for i, r in enumerate(rows, start=1):
        ranking.append((i, r["team_name"], r["total_score"]))
    return ranking

if __name__ == "__main__":
    # 프로그램 시작 시 한 번만 DB를 초기화해서 테이블과 인덱스 생성
    init_db()

    # 필요한 데이터들 
    players = [
        ("숭실타이거즈", "강인구", [20, 20, 15, 15, 20]),
        ("서울다이노스", "오타니", [20, 20, 18, 17, 20]),
        ("코리아히어로즈", "류현진", [20, 20, 20, 20, 20]),
        ("실리카겔", "김한주", [20, 20, 20, 20, 2]),
    ]

    # 시도별 점수는 메인 파일에서 리스트에서만 관리하다가 최종 점수만 DB에 저장
    for team_name, manager_name, scores in players:
        team_key = login(team_name, manager_name)
        sid = start_session(team_key)

        final_score = sum(scores)
        total = save_total_score(sid, final_score)

    print("\n[최근 세션 랭킹 Top 10]")
    for rank, team_name, score in get_ranking(10, mode="recent"):
        print(f"{rank}위 | {team_name} | {score}")

    print("\n[명예의 전당(최고점) Top 10]")
    for rank, team_name, score in get_ranking(10, mode="best"):
        print(f"{rank}위 | {team_name} | {score}")
