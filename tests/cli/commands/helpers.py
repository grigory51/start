from __future__ import annotations


class FakeContext:
    def __init__(self, *outputs: str) -> None:
        self.outputs = list(outputs)
        self.calls: list[tuple[tuple[str, ...], tuple[int, ...]]] = []

    async def run(
        self, *argv: str, allowed_codes: tuple[int, ...] = (0,)
    ) -> str:
        self.calls.append((argv, allowed_codes))
        return self.outputs.pop(0)
