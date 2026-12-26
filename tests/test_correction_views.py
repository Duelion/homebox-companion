from unittest.mock import AsyncMock

import pytest

from homebox_companion.tools.vision import corrector


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [[], ["side", "back"]])
async def test_correction_views_reach_completion(monkeypatch, extra):
    complete = AsyncMock(return_value={"items": []})
    monkeypatch.setattr(corrector, "vision_completion", complete)
    await corrector.correct_item("front", {"name": "lamp"}, "Read label", additional_image_uris=extra)
    assert complete.await_args is not None
    assert complete.await_args.kwargs["image_data_uris"] == ["front", *extra]
