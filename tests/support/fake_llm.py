"""A stand-in for the model client: returns prepared answers in order and records the prompts."""

import json

from pydantic import BaseModel

from patchloop.llm.client import LLMError, Messages, T


class FakeLLMClient:
    """Test double with the same interface as `LiteLLMClient`."""

    def __init__(self, answers: list[BaseModel | dict]) -> None:
        self._answers = list(answers)
        self.calls: list[Messages] = []

    def complete(self, messages: Messages, schema: type[T]) -> T:
        self.calls.append(messages)
        if not self._answers:
            raise LLMError("FakeLLMClient has no prepared answers left")
        answer = self._answers.pop(0)
        data = answer.model_dump() if isinstance(answer, BaseModel) else answer
        return schema.model_validate(json.loads(json.dumps(data)))
