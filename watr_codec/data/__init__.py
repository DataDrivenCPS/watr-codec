"""Compatibility import for the PyPES package resources."""

import sys

from ..pypes import data

sys.modules[__name__] = data
