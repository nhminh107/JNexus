import os
import unittest

from dotenv import load_dotenv

from source.core.agent_loop import PurePythonAgent
from source.memory.context import SUMMARY_PREFIX

load_dotenv()


class TestAgentLoopCompactMemoryReal(unittest.IsolatedAsyncioTestCase):
    async def test_compact_memory_real_8_messages(self) -> None:
        if not os.getenv("DEEPSEEK_API_KEY"):
            self.skipTest("Thiếu DEEPSEEK_API_KEY trong môi trường hoặc .env")

        agent = PurePythonAgent()
        history: list[dict] = []
        prompts = [
            "Chào bạn, tôi tên Minh, đang xây hệ thống Agent Harness bằng Python. Trả lời 1 câu ngắn.",
            "Quy ước: mọi câu trả lời của bạn chỉ tối đa 1 câu ngắn gọn.",
            "Hãy nhớ mã dự án là JNEXUS-42 và ngân sách tối đa là 15 triệu đồng.",
            "Tôi thích cà phê đen không đường.",
            "Đang test lượt 5, chỉ trả lời đúng: OK 5.",
            "Đang test lượt 6, chỉ trả lời đúng: OK 6.",
            "Đang test lượt 7, chỉ trả lời đúng: OK 7.",
            "Nhắc lại tên tôi, mã dự án và ngân sách tối đa trong 1 câu ngắn.",
        ]

        try:
            for i, prompt in enumerate(prompts, start=1):
                reply = await agent.agent_loop(
                    user_input=prompt,
                    history=history,
                    allowed_doc_ids=set(),
                )
                summary_msgs = [
                    m for m in history
                    if m.get("role") == "system"
                    and str(m.get("content", "")).startswith(SUMMARY_PREFIX)
                ]
                print(
                    f"\n[Turn {i}] history_len={len(history)}, "
                    f"has_summary={bool(summary_msgs)} | reply={reply}"
                )

                if i <= 5:
                    self.assertEqual(len(summary_msgs), 0)
                else:
                    self.assertEqual(len(summary_msgs), 1)
        finally:
            await agent.client.close()

        summary_text = history[1]["content"]
        print("\n=== COMPACTED SUMMARY ===\n" + summary_text)

        # Sau 8 lượt với k=5: còn 1 system prompt + 1 summary + 5 lượt gần nhất (lượt 4..8).
        self.assertEqual(history[0]["role"], "system")
        self.assertTrue(summary_text.startswith(SUMMARY_PREFIX))
        kept_users = [m["content"] for m in history if m.get("role") == "user"]
        self.assertEqual(kept_users, prompts[3:])

        # Thông tin từ 3 lượt đầu đã bị đẩy vào summary và model vẫn nhớ ở lượt 8.
        self.assertIn("JNEXUS-42", summary_text)
        self.assertIn("JNEXUS-42", reply)
        self.assertIn("Minh", reply)


if __name__ == "__main__":
    unittest.main()
