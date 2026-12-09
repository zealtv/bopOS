# master_term.py
"""
The master term a node holds for its engine (contract sec 4.1, 4.2, 10).

bopos.py keeps the last master it heard and stores it under STORE_KEY, so a
box set up over the network boots without one at that level. runcontext.py
reads the same stored value into the engine's launch context, so an engine
starts at it rather than at its own 1.0. Both use this module, so the key and
the accepted values can't drift apart.
"""

import math

# Framework keys share the persistence store with engine /store keys (sec 10);
# the `os.` prefix keeps this one out of a patch's likely names.
STORE_KEY = "os.master"


def value(raw, clamp=False):
    """A master in 0..1 as a float, or None.

    OSC carries float32, so 0.3 arrives as 0.30000001; six significant digits,
    as the dashboard sends it, keeps stored values and the repeat check exact.
    With clamp, a finite number outside 0..1 is held at the bound the engine
    would clip it to; without it (a stored value), it is rejected.
    """
    if isinstance(raw, bool):
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if clamp:
        number = min(1.0, max(0.0, number))
    elif not 0.0 <= number <= 1.0:
        return None
    return float(format(number, ".6g"))


def stored(store):
    """The stored master, or None when there is none or it is damaged."""
    values = store.get(STORE_KEY)
    return value(values[0]) if values else None
