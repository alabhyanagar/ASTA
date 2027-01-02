from asta.m5d.db import run_db_check
from asta.m5d.models import parse_check


class Cur:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 1
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def execute(self, sql, params=None):
        if "INSERT INTO users" in sql and "dup" in sql:
            raise Exception("UniqueViolation")
        self._sql = sql
    def fetchone(self):
        return (1,) if "information_schema" in getattr(self, "_sql", "") else (2,)


class Conn:
    def cursor(self): return Cur(self)
    def rollback(self): pass
    def close(self): pass


def test_db_cycle():
    check = parse_check("db", {
        "id": "d1", "name": "db", "up_command": ["python", "migrate.py", "up"],
        "down_command": ["python", "migrate.py", "down"],
        "expect_tables": ["users"],
        "constraint_probes": [{"kind": "unique", "name": "dup-email",
                               "sql": "INSERT INTO users(email) VALUES ('dup')"}],
        "seed_personas": [{"persona": "admin", "sql": "INSERT INTO users VALUES (1)",
                           "table": "users", "expect_rows": 2}]})
    clients = {"postgres": Conn(), "run_command": lambda cmd: (0, "")}
    result = run_db_check(None, check, spec={}, clients=clients)
    assert result["status"] == "passed", result
    names = [a["name"] for a in result["assertions"]]
    assert "migration_down" in names and "migration_reapply" in names


def test_mysql_unsupported():
    check = parse_check("db", {"id": "d1", "name": "db", "engine": "mysql",
                               "up_command": ["x"]})
    result = run_db_check(None, check, spec={})
    assert result["status"] == "unsupported"
    assert "not measured" in result["first_error"]
