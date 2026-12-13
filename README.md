# ClampPVM

Opt-in saturating arithmetic mode for CPython (`v3.16.0a2`) clamping integer and floating-point arithmetic inside configured `[min, max]` bounds.

---

## Why It Exists

In numerical simulations, industrial control loops, and signal processing, values often represent bounded physical quantities (e.g., `0%–100%` capacity or `[-1.0, 1.0]` amplitude). Standard Python arithmetic grows unboundedly unless every calculation is manually wrapped in `min()` / `max()`. `ClampPVM` pushes saturation into CPython's bytecode evaluator (`Python/bytecodes.c`) and C helper (`Python/clamp.c`) so standard `+`, `-`, `*`, `+=`, `-=`, `*=` clamp automatically inside scoped blocks (`with clamp_scope(min_val, max_val):`) while recording `clamped_count` telemetry. *(No microbenchmarks comparing VM clamping vs. Python `min()`/`max()` were run in this repo.)*

---

## Quick Start

```bash
# 1. Clone this repository
git clone https://github.com/Orionpluxary/ClampPVM.git
cd ClampPVM

# 2. Option A: Install pre-built WSL/Linux SDK tarball into /opt/clamp-pvm -> /usr/local/bin/clamp-python
sudo bash scripts/install.sh

#    Option B: Clone pinned CPython (v3.16.0a2), patch, regenerate cases, compile, and package
bash scripts/build.sh
```

Commands verified in this session against `/usr/local/bin/clamp-python`:

```bash
# Check runtime banner
clamp-python -c "import sys; print(sys.version)"

# Run industrial tank gauge simulation (compare ClampPVM vs. unmodified Python)
clamp-python examples/01_gauge_monitoring.py
python3 examples/01_gauge_monitoring.py

# Run runtime regression suite and offline SDK/patcher unit tests
clamp-python tests/test_clamp_pvm.py -v
python3 -m unittest tests/test_sdk_and_patcher.py -v
```

---

## Example Output

Observed in WSL Ubuntu against `/usr/local/bin/clamp-python` (`3.16.0a2+dev [ClampPVM]`):

```text
$ clamp-python -c "import sys; print(sys.version)"
3.16.0a2+dev [ClampPVM] (heads/main-dirty:32b51e3, Nov 24 2026, 06:27:59) [GCC 15.2.0]

$ clamp-python examples/01_gauge_monitoring.py
======================================================================
  EXAMPLE 01: Industrial Tank & Sensor Gauge Monitoring
======================================================================

[+] Running under ClampPVM Runtime.

--- Simulation Mode: CLAMPED [ClampPVM] ---
Initial Tank Level: 50%
  Cycle 1: Moderate Inflow     | delta:  +20% | level:   70% [NORMAL]
  Cycle 2: Heavy Rain Surge    | delta:  +65% | level:  100% [NORMAL]
  Cycle 3: Emergency Outflow   | delta:  -90% | level:   10% [NORMAL]
  Cycle 4: Secondary Refill    | delta: +140% | level:  100% [NORMAL]
  Cycle 5: Drain Operation     | delta:  -60% | level:   40% [NORMAL]

Simulation complete: Final Level = 40%
Telemetry: Intercepted 4 hardware boundary violations!

SUCCESS: Tank capacity bounds remained 100% intact throughout simulation.

$ python3 examples/01_gauge_monitoring.py
======================================================================
  EXAMPLE 01: Industrial Tank & Sensor Gauge Monitoring
======================================================================

[!] Running under standard Python (Unmodified).

--- Simulation Mode: UNCLAMPED [Standard Python] ---
Initial Tank Level: 50%
  Cycle 1: Moderate Inflow     | delta:  +20% | level:   70% [NORMAL]
  Cycle 2: Heavy Rain Surge    | delta:  +65% | level:  135% [CRITICAL OVERFLOW!]
  Cycle 3: Emergency Outflow   | delta:  -90% | level:   45% [NORMAL]
  Cycle 4: Secondary Refill    | delta: +140% | level:  185% [CRITICAL OVERFLOW!]
  Cycle 5: Drain Operation     | delta:  -60% | level:  125% [CRITICAL OVERFLOW!]

Final Unconstrained Tank Level: 125%
Note: In physical reality, levels outside [0%, 100%] cause equipment damage!

$ clamp-python tests/test_clamp_pvm.py -v
...
----------------------------------------------------------------------
Ran 9 tests in 0.020s

OK

$ python3 -m unittest tests/test_sdk_and_patcher.py -v
test_bounds_validation_rejects_bool_nan_and_inverted ... ok
test_clamp_scope_and_context_restore_state ... ok
test_patch_cpython_applies_and_checks_anchors ... ok
----------------------------------------------------------------------
Ran 3 tests in 0.286s

OK
```

---

## How It Works

* `src/pycore_clamp.h` & `src/clamp.c`: Define `_Py_Clamp_State` (`enabled`, `min_bound`, `max_bound`, `clamped_count`) and `_Py_Clamp_Apply(oparg, res_o)` for `int` and `float` addition, subtraction, multiplication, and in-place variants.
* `Python/bytecodes.c`: Adds `EXIT_IF(_Py_Clamp_State.enabled);` guards to specialized arithmetic uops (falling back to `_BINARY_OP`) and passes `_BINARY_OP` results through `_Py_Clamp_Apply()`.
* `Python/flowgraph.c`: Disables compile-time constant folding for `+`, `-`, `*` so literal expressions respect dynamic runtime mode changes.
* `Python/sysmodule.c`, `Python/getversion.c`, `Lib/platform.py`: Register `sys.set_clamp_bounds`, `sys.set_clamp_mode`, `sys.get_clamp_mode`, `sys.get_clamp_bounds`, `sys.get_clamp_stats`, `sys.reset_clamp_stats`, `PVM_CLAMP*` startup env vars, and the `[ClampPVM]` version tag.
* `src/clamp_pvm.py`: Exposes `clamp_scope(min_val, max_val)` with `bool`/`NaN`/inverted-bound validation and nested state restoration.

```mermaid
flowchart TD
    A["BINARY_OP (+, -, *, +=, -=, *=)"] --> B{"_Py_Clamp_State.enabled?"}
    B -- "No (Default)" --> C["Standard CPython Result"]
    B -- Yes --> D["De-optimize uops & compute result"]
    D --> E["_Py_Clamp_Apply(oparg, res)"]
    E --> F["Clamp int/float to [min, max] + increment clamped_count"]
```

---

## Limitations

* **Covered operators:** Clamping applies only to `BINARY_OP` `+`, `-`, `*` and `+=`, `-=`, `*=` on `int`/`float`. Division, power, bitwise ops, `math.*`, and built-in C extensions (e.g., `sum()`) are unchanged.
* **Process-global state:** `_Py_Clamp_State` is a global C struct rather than per-`PyThreadState`, so concurrent threads share mode and bounds.
* **Constant folding disabled:** `Python/flowgraph.c` disables constant folding for `+`, `-`, `*` across compiled code so runtime switches work uniformly.
* **Pre-built runtime vs. source build:** Runtime checks above ran on the pre-built WSL `/opt/clamp-pvm` binary (`3.16.0a2+dev`); `scripts/patch_cpython.py` also applied cleanly against a fresh `v3.16.0a2` checkout. Unpatched `python3` lacks `sys.set_clamp_mode`.

---

## License

Dual-licensed (see [`LICENSE`](LICENSE)): CPython C/header modifications follow the Python Software Foundation License Version 2 (`PSFL-2.0`); original Python SDK, patcher, scripts, examples, and tests use the MIT License.

---

## Credits

* **Upstream CPython:** Built on [python/cpython (`v3.16.0a2`)](https://github.com/python/cpython/tree/v3.16.0a2), licensed under the [Python Software Foundation License Version 2 (`PSFL-2.0`)](https://github.com/python/cpython/blob/v3.16.0a2/LICENSE).
