"""Compatibility import for the PyPES converter."""

import sys

from .pypes import to_watr

sys.modules[__name__] = to_watr
