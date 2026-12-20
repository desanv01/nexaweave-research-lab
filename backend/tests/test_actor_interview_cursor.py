"""Guided interview traces use a cursor and exact question per platform."""
import sqlite3
import json
from pathlib import Path
from types import SimpleNamespace


def test_same_timestamp_missing_reply_and_other_prompt(tmp_path):
    from scripts.native_interview_cursor import InterviewCursor

    handler = SimpleNamespace(simulation_dir=tmp_path)
    for platform in ('twitter', 'reddit'):
        db = sqlite3.connect(Path(tmp_path, platform + '_simulation.db'))
        try:
            db.execute('CREATE TABLE trace(action,user_id,info,created_at)')
            def emit(actor, prompt, answer):
                db.execute("INSERT INTO trace VALUES ('interview',?,?,42)",
                           (actor, json.dumps(dict(prompt=prompt, response=answer))))
                db.commit()

            emit(1, 'Question', 'stale')
            InterviewCursor.begin(handler, platform, [dict(agent_id=i, prompt='Question') for i in range(4)])
            emit(0, 'Question', 'new')
            emit(2, 'Other', 'foreign')
            emit(3, 'Question', 'first')
            emit(3, 'Question', 'duplicate')
            assert [InterviewCursor.result(handler, i, platform)['response'] for i in range(4)] == [
                'new', None, None, None,
            ]
            assert InterviewCursor.result(handler, 0, platform)['response'] is None
        finally:
            db.close()
