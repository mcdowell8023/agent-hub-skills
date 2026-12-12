import unittest
from qoder_acp import PendingPrompts

class PromptTests(unittest.TestCase):
    def test_reports_empty_success_while_preserving_actual_text(self):
        state = PendingPrompts()
        p = {"id": 1, "method": "session/prompt", "params": {"sessionId": "s"}}
        state.client(p, 0)
        self.assertEqual(len(state.tick(30)),1)
        self.assertEqual(state.tick(90),[])
        end = {"id":1,"result":{"stopReason":"end_turn"}}
        events = state.server(end)
        self.assertIn("error",events[-1])
        self.assertIn("空",events[0]["params"]["update"]["content"]["text"])
        state.client(p,100)
        update = {"method":"session/update","params":{"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"OK"}}}}
        self.assertEqual(state.server(update),[update])
        self.assertEqual(state.server(end),[end])

    def test_no_replay_or_false_error_for_cancel(self):
        state = PendingPrompts()
        state.client({"id":2,"method":"session/prompt","params":{"sessionId":"s"}},0)
        state.client({"method":"session/cancel","params":{"sessionId":"s"}},1)
        end={"id":2,"result":{"stopReason":"cancelled"}}
        self.assertEqual(state.tick(90),[])
        self.assertEqual(state.server(end),[end])

    def test_queue_error_survives(self):
        state=PendingPrompts()
        state.client({"id":1,"method":"session/prompt","params":{"sessionId":"s"}},0)
        err={"id":1,"error":{"code":-32603,"message":"RESOURCE_LIMIT isQueued retryAfterSeconds=60"}}
        items=state.server(err)
        self.assertIn("排队",items[0]["params"]["update"]["content"]["text"])
        self.assertEqual(items[-1],err)

if __name__=="__main__":unittest.main()
