from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import json
import operator
import os
from typing import Annotated, Any, TypedDict

from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel

from source.tools import search_docs, search_docs_tool_spec

SYSTEM_PROMPT = (
    "Bạn là trợ lý hỏi đáp tài liệu. "
    "Với câu chào hoặc trò chuyện thông thường, trả lời trực tiếp không cần gọi tool. "
    "Khi câu hỏi liên quan đến tài liệu, hãy gọi `search_docs` để tra cứu. "
    "Luôn trích dẫn `doc_id` và `page` từ kết quả trả về. "
    "Nếu không tìm thấy bằng chứng trong tài liệu, hãy nêu rõ phần còn thiếu và không tự bịa."
)


class PurePythonAgent:
    def __init__(self, max_steps = 20, model = "deepseek-chat"):

        self.client = OpenAI(
            api_key=os.environ["DEEPSEEK_API_KEY"], 
            base_url="https://api.deepseek.com",
            timeout=30.0,
        )

        self.TOOLS = [{
            "type": "function", 
            "function": search_docs_tool_spec()
        }]

        self.model = model
        self.max_steps = max_steps
    def __excute_tool(self,name: str, raw_args: str, allowed_doc_id: set[str]) -> str:
        if name != "search_docs": 
            return json.dumps({"error": f"Tool không được phép: {name}", "code": 409}, ensure_ascii=False)

        try:
            args = json.load(raw_args)
            chunks = search_docs(
                query=args["query"], 
                top_k=args.get("top_k", 3),
                allowed_doc_ids=allowed_doc_id
            )

            return json.dump([c.model_dump() for c in chunks], ensure_ascii=False)

        except Exception as exc: 
            return json.dumps({"error": str(exc), "code": 400}, ensure_ascii=False)

    def agent_loop(self, user_input: str, history: list[dict], allowed_doc_ids: set[str]): 
        if not history:
            history.append({
                "role": "system",
                "content": SYSTEM_PROMPT
            })
        history.append({"role": "user", "content": user_input})

        for step in range(1, self.max_steps + 1): 
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=history, 
                tools=self.TOOLS
            )

            msg = resp.choices[0].message

            assistant_msg: dict = {"role": "assistant", "content": msg.content or ""}

            if msg.tool_calls:
                assistant_msg["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
            history.append(assistant_msg)

            if not msg.tool_calls:
                return msg.content or ""

            for tc in msg.tool_calls:
                result = self.__excute_tool(tc.function.name, tc.function.arguments, allowed_doc_ids)
                history.append({
                    "role": "tool", 
                    "tool_call_id": tc.id, 
                    "content": result
                })