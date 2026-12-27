"""Hypothesis profiles for the property suite (scon-b2j); see README.md, "Profiles".

``HYPOTHESIS_PROFILE`` picks the profile; unset means ``default``.
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, Phase, settings

_SUPPRESSED = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.large_base_example]

# Fast gate profile: fresh random examples every run, bounded cost (no shrink),
# and a reproduce blob on failure.
settings.register_profile(
    "default",
    max_examples=15,
    derandomize=False,
    database=None,
    deadline=None,
    phases=[Phase.explicit, Phase.reuse, Phase.generate, Phase.target],
    print_blob=True,
    suppress_health_check=_SUPPRESSED,
)

# Bug-hunting profile: many random examples and full shrinking.
settings.register_profile(
    "deep",
    max_examples=300,
    derandomize=False,
    deadline=None,
    phases=list(Phase),
    print_blob=True,
    suppress_health_check=_SUPPRESSED,
)

settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE") or "default")
