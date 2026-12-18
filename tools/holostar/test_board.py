"""Run from the repository root with python3 -m unittest tools.holostar.test_board."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from tools.holostar.collector import classify, identify, project_key, snapshot


class BoardTest(unittest.TestCase):
    def test_voice_only_without_codex_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = snapshot(home, home / "project", "all")
            self.assertEqual(data["selected"], "all")
            self.assertEqual(data["main"], [])
            self.assertEqual(data["runs"], [])
            self.assertEqual(list(data["projects"].values()), ["project"])
            self.assertEqual(list(home.iterdir()), [])

    def test_role_from_path_or_native_metadata(self):
        roles = {"engineer", "audio-evaluator"}
        self.assertEqual(identify("worker", "/root/engineer_tests", roles), ("engineer", "tests"))
        self.assertEqual(identify(None, "/root/audio_evaluator_compare", roles),
                         ("audio-evaluator", "compare"))
        self.assertEqual(identify("engineer", "/root/tests", roles), ("engineer", "tests"))
        self.assertEqual(identify(None, "/root/engineering", roles), ("", "engineering"))

    def test_status(self):
        self.assertEqual(classify(None, 0), "starting")
        self.assertEqual(classify(None, 99_000), "unknown")
        self.assertEqual(classify("inProgress", 1_000), "running")
        self.assertEqual(classify("inProgress", 301_000), "quiet")
        for state in ("interrupted", "completed", "failed"):
            self.assertEqual(classify(state, 999_000), state)

    def test_realistic_followup_and_project_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "agents").mkdir()
            (home / "agents/critic.toml").touch()
            (home / "config.toml").write_text("[agents]\nmax_concurrent_threads_per_session = 3\n")
            project = home / "repo"
            (project / ".codex/agents").mkdir(parents=True)
            (project / ".codex/agents/audio-evaluator.toml").touch()
            now = int(time.time())
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
                db.executescript("""
                    CREATE TABLE threads(id, cwd, agent_nickname, agent_role, agent_path, model,
                        reasoning_effort, created_at, updated_at_ms, thread_source, archived, title);
                    CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id, status);
                    INSERT INTO thread_spawn_edges VALUES ('root','child','open');
                """)
                db.executemany("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [
                    ("root",str(project),None,None,None,"m","high",now,now*1000,"user",0,"SECRET"),
                    ("child",str(project),"Ada",None,"/root/critic_demo","m","high",now,now*1000,
                     "subagent",0,"SECRET"),
                    ("old","/other","Grace",None,"/root/old","m","high",1,1,"subagent",0,"SECRET"),
                ])
                db.commit()
            with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db:
                db.executescript("""
                    CREATE TABLE thread_turns(thread_id,turn_id,rollout_ordinal,status,started_at,
                        completed_at,duration_ms);
                    CREATE TABLE thread_items(thread_id,turn_id,rollout_ordinal,item_type,
                        created_at_ms,completed_at_ms,item_json);
                    INSERT INTO thread_turns VALUES ('child','first',1,'completed',10,11,1012);
                    INSERT INTO thread_items VALUES ('child','first',1,'commandExecution',10000,
                        11012,'SECRET');
                """)
                result = snapshot(home, project)
                self.assertEqual(result["limit"], 3)
                self.assertEqual(len(result["runs"]), 1)
                self.assertEqual(result["runs"][0]["state"], "completed")
                self.assertEqual(result["runs"][0]["duration"], 1012)
                self.assertEqual(result["runs"][0]["role"], "critic")
                self.assertNotIn("SECRET", json.dumps(result))
                self.assertNotIn(str(home), json.dumps(result))
                self.assertIn("audio-evaluator", result["roles"])
                db.execute("INSERT INTO thread_turns VALUES ('child','next',2,'inProgress',?,NULL,NULL)",
                           (now,))
                db.commit()
                result = snapshot(home, project)
                self.assertEqual([r["state"] for r in result["runs"]], ["running", "completed"])
                other = snapshot(home, project, project_key("/other"))
                self.assertEqual(other["runs"][0]["state"], "unknown")
                self.assertNotIn("audio-evaluator", other["roles"])
                self.assertEqual(len(snapshot(home, project, "all")["runs"]), 3)


if __name__ == "__main__":
    unittest.main()
