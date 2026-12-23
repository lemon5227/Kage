"""Round 9 regression tests: avatar_animation bug fix + hot-path regex hoisting."""

import re


# ---------------------------------------------------------------------------
# AvatarAnimation.select_motion AttributeError fix
# ---------------------------------------------------------------------------

class TestAvatarAnimationSelectMotion:
    """`select_motion` was previously accessing self.motion.emotion_weights,
    but emotion_weights is on ExpressionConfig (self.expression). This caused
    an AttributeError on the first call after cooldown expired.
    """

    def test_select_motion_does_not_crash(self):
        from core.avatar_animation import AvatarAnimation
        av = AvatarAnimation()
        # Default cooldown is 4s but _last_motion_time = 0.0 so first call
        # should be unconstrained.
        out = av.select_motion("happy")
        # Should return an int index, not raise AttributeError
        assert out is None or isinstance(out, int)

    def test_select_motion_returns_index_for_known_emotion(self):
        from core.avatar_animation import AvatarAnimation
        av = AvatarAnimation()
        out = av.select_motion("happy")
        assert isinstance(out, int)
        # Must be a valid Tap or Idle index
        assert 0 <= out < max(av.motion.groups.values())

    def test_select_motion_for_unknown_emotion_uses_default_weights(self):
        """An emotion not in expression.emotion_weights should fall back to
        motion.weights without raising."""
        from core.avatar_animation import AvatarAnimation
        av = AvatarAnimation()
        out = av.select_motion("nonexistent")
        assert out is None or isinstance(out, int)


# ---------------------------------------------------------------------------
# realtime_handlers — hoisted regex patterns
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# realtime_lane.extract_correction_text — hoisted
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# router.KageRouter — hoisted patterns
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# tools/html_ops.strip_html_tags — hoisted fallback patterns
# ---------------------------------------------------------------------------

class TestHtmlOpsHoistedPatterns:
    def test_patterns_hoisted(self):
        from core.tools import html_ops
        assert isinstance(html_ops._RE_HTML_SCRIPT, re.Pattern)
        assert isinstance(html_ops._RE_HTML_STYLE, re.Pattern)
        assert isinstance(html_ops._RE_HTML_TAG, re.Pattern)

    def test_strip_html_tags_basic(self):
        from core.tools.html_ops import strip_html_tags
        out = strip_html_tags("<p>hello <b>world</b></p>")
        # Either parser path gives "hello world"
        assert "hello" in out and "world" in out

    def test_strip_html_tags_removes_script_blocks(self):
        from core.tools.html_ops import strip_html_tags
        out = strip_html_tags("<p>visible</p><script>alert(1)</script>")
        assert "visible" in out
        assert "alert" not in out
