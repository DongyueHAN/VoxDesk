"""Per-experiment plugin selection. Registrations are trusted local Python code."""
from dataclasses import dataclass
from functools import partial
from inspect import signature
from typing import Callable

from .matrix import PLUGIN_DEFAULTS


# Positional inputs are the contract; dependencies are injected by keyword.
INPUTS = {
    "A1": "session", "A2": "session", "A3": "rows", "A4": "rows",
    "B1": "", "B2": "rows", "B3": "rows",
    "C1": "rows request", "C2": "rows request", "C3": "rows request", "C4": "rows request",
    "D1": "request skill", "D2": "request", "D3": "index query k",
    "D4": "ranking rows query", "D5": "rows ranking request",
    "E1": "request", "E2": "rows request",
}


@dataclass(frozen=True)
class Strategy:
    function: Callable
    providers: tuple[str, ...]
    requires: dict[str, tuple[str, ...]]
    implements: str


class Registry:
    def __init__(self):
        self._entries = {axis: {} for axis in INPUTS}

    def register(self, axis, name, function, *, providers=(), requires=None, implements=None):
        if axis not in INPUTS or not isinstance(name, str) or not name.strip():
            raise ValueError(f"invalid plugin {axis}={name}")
        if name in self._entries[axis]:
            raise ValueError(f"duplicate plugin {axis}={name}")
        # A new implementation can explicitly satisfy an existing peer contract.
        if implements is not None and implements not in self._entries[axis]:
            raise ValueError(f"unknown contract {axis}={implements}")
        if isinstance(providers, str) or len(set(providers)) != len(providers):
            raise ValueError("expected distinct provider names")
        pairs = {}
        for other, choices in (requires or {}).items():
            if other not in INPUTS or other == axis or not choices or isinstance(choices, str):
                raise ValueError(f"invalid requirement for {axis}={name}: {other}")
            pairs[other] = tuple(choices)
        try:
            signature(function).bind(*([None] * len(INPUTS[axis].split())),
                                     **dict.fromkeys(providers))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"bad signature for {axis}={name}: {exc}") from exc
        self._entries[axis][name] = Strategy(function, tuple(providers), pairs, implements or name)

    def catalog(self):
        return {a: {n: dict(inputs=INPUTS[a], providers=s.providers, requires=s.requires.copy(),
                         implements=s.implements)
                    for n, s in group.items()} for a, group in self._entries.items()}

    def select(self, overrides):
        config = PLUGIN_DEFAULTS | overrides
        if extra := config.keys() - INPUTS.keys():
            raise ValueError(f"unknown axes: {sorted(extra)}")
        selected = {}
        for axis, name in config.items():
            if not isinstance(name, str) or name not in self._entries[axis]:
                raise ValueError(f"unregistered plugin {axis}={name}")
            selected[axis] = self._entries[axis][name]
        for axis, spec in selected.items():
            for other, choices in spec.requires.items():
                if config[other] not in choices and selected[other].implements not in choices:
                    raise ValueError(f"{axis}={config[axis]} requires {other} in {choices}")
        return config, selected


def default_registry():
    from . import plugin_data, plugin_search, hybrid, postprocess, rerank
    registry = Registry()
    plugin_data.install(registry)
    plugin_search.install(registry)
    hybrid.install(registry)
    rerank.install(registry)
    postprocess.install(registry)
    return registry


def compose_plan(overrides):
    """Assign reproducible identifiers to ad hoc CLI combinations."""
    import hashlib
    import json
    from .contracts import Plan
    config, selected = default_registry().select(overrides)
    name = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:16]
    external = any(set(s.providers) - {"path"} for s in selected.values())
    return Plan("CUSTOM-" + name, "自选插件组合", None, config,
                "external" if external else "ready")


def assemble(overrides=None, *, registry=None, path=":memory:", **providers):
    """Validate all 18 slots before opening a store or invoking any plugin."""
    from .pipeline import Pipeline
    registry = registry if registry is not None else default_registry()
    config, selected = registry.select({} if overrides is None else overrides)
    providers["path"] = path
    if "vector_index" in providers:
        providers["vector_index"] = getattr(providers["vector_index"], "dense_scores", None)
    bound = {}
    for axis, spec in selected.items():
        for key in spec.providers:
            if key not in providers or (key != "path" and not callable(providers[key])):
                raise ValueError(f"{axis}={config[axis]} requires provider {key}")
        bound[axis] = partial(spec.function, **{k: providers[k] for k in spec.providers})
    return Pipeline(config, bound)
