"""`image_sizes`: a thumbnail must be smaller than the photo. Today's ranges can't overlap (photo ≥ 1024,
thumbnail ≤ 800), so the rule is checked with wider ranges, as a later range change could allow."""

import copy

import pytest
from pydantic import ValidationError

from app.schemas.meta import CONFIG_RULES, ImageSizes
from app.services.meta import checked

WIDE_RULES = copy.deepcopy(CONFIG_RULES)
WIDE_RULES["limits_ranges"]["image_sizes"]["thumb_side"]["max"] = 2048


def test_a_thumbnail_as_big_as_the_photo_is_refused_on_thumb_side() -> None:
    value = {"photo_max_side": 1200, "thumb_side": 1200, "avatar_side": 512, "webp_quality": 85}

    with pytest.raises(ValidationError) as caught:
        ImageSizes.model_validate(value, context=WIDE_RULES)

    (error,) = caught.value.errors()
    assert error["loc"] == ("thumb_side",)
    assert (error["type"], error["ctx"]) == ("too_large", {"max": 1199})


def test_a_saved_pair_that_only_fails_together_keeps_every_default() -> None:
    default = {"photo_max_side": 2048, "thumb_side": 400, "avatar_side": 512, "webp_quality": 85}
    saved = {
        "photo_max_side": 1100,
        "thumb_side": 1500,
        "avatar_side": 300,
        "webp_quality": 85,
    }  # each fine beside the defaults

    sizes = checked(ImageSizes, saved, default, "image_sizes", WIDE_RULES)

    assert sizes.model_dump() == default
