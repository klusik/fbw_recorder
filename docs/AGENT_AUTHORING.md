# Agent authoring guide

The root `AGENTS.md` and `.agent-local/CONTRACTS.md` are normative. Write the
declaration, type annotations, docstring, and policy explanation together.

## Source file headers

Every owned Python module starts with these native comments, with exact path and
truthful module type, purpose, and responsibilities:

```python
# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/example.py
# Module Type: Service
# Purpose: Describe the module's actual purpose.
# Responsibilities: Describe the behavior owned by this module.
# Author: Rudolf Klusal
# License: GPL-3.0-only
```

Adapted upstream material retains its original copyright and license notices;
add FBW Recorder attribution without replacing them. The project is GPL-3.0-only.

## Declarations

Use standard GIL CPython 3.14.10 and native annotations for all parameters and
returns. Avoid `Any`,
future annotations, local imports, broad exception catches, and dynamic escapes
from static contracts. Put a purpose sentence first in each typed Google-style
docstring. Document every explicit parameter, its type and meaning, and the
actual return including `None`. Class docstrings describe purpose. Anonymous
functions do not need docstrings, but their explicit parameters remain typed.

Operational numeric constants need a nearby docstring or comment containing
`Type:`, `Units:`, `Scope:`, `Consumers:`, and `Rationale:`. No baseline is used
to excuse existing policy violations. Prefer descriptive names and explicit
error accounting at isolation boundaries.
