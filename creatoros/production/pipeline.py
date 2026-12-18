"""Pipeline definitions (versioned data) and the compiler that turns one into an execution plan.

A definition names registered steps, wires their inputs to earlier outputs, sets their configuration,
says which nodes run once per item of a list, and which run only under a condition. The compiler
refuses anything the engine could not run: unknown steps, bad settings, missing or wrongly typed
inputs, a single input fed from a fan-out, fan-out on a step that does not support it, cycles, and
conditions that cut off a node something else needs. Editing a pipeline never needs engine code.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import pathlib

from .registry import ARTEFACT_TYPES, STEPS, TREATMENTS, base_type, digest, is_list, is_optional, load_all

HERE = pathlib.Path(__file__).parent / "pipelines"


class PipelineError(ValueError):
    pass


@dataclasses.dataclass
class Node:
    id: str
    step: str
    step_version: int
    inputs: dict            # slot -> (source, slot) where source is "input" or a node id
    config: dict
    foreach: dict | None
    outputs: dict           # slot -> type (a list type if the node fans out)


@dataclasses.dataclass
class Plan:
    name: str
    version: int
    hash: str
    params: dict
    order: list[Node]
    inputs: dict

    def describe(self) -> list[dict]:
        return [{"node": n.id, "step": f"{n.step}@{n.step_version}", "after": sorted({src for src, _ in n.inputs.values() if src != "input"}),
                 "foreach": n.foreach, "config": n.config} for n in self.order]


def load_builtin(name: str) -> dict:
    return json.loads((HERE / f"{name}.json").read_text())


def definition_hash(defn: dict) -> str:
    return digest("pipeline", defn)


def _cond(when, params) -> bool:
    if when is None:
        return True
    if set(when) != {"param", "equals"}:
        raise PipelineError(f"a condition needs exactly 'param' and 'equals', got {sorted(when)}")
    if when["param"] not in params:
        raise PipelineError(f"condition uses unknown parameter '{when['param']}'")
    return params[when["param"]] == when["equals"]


def compile(defn: dict, params: dict | None = None) -> Plan:
    load_all()
    for k in ("name", "version", "inputs", "nodes"):
        if k not in defn:
            raise PipelineError(f"definition is missing '{k}'")
    if not isinstance(defn["version"], int) or defn["version"] < 1:
        raise PipelineError("version must be a whole number from 1")
    known_params = dict(defn.get("params", {}))
    for k in (params or {}):
        if k not in known_params:
            raise PipelineError(f"unknown parameter '{k}'")
    known_params.update(params or {})
    for t in defn.get("treatments", []):
        if t not in TREATMENTS:
            raise PipelineError(f"treatment '{t}' is not registered")
    for name, t in defn["inputs"].items():
        if base_type(t) not in ARTEFACT_TYPES:
            raise PipelineError(f"input '{name}' has unknown type '{t}'")
    ids = [n.get("id") for n in defn["nodes"]]
    if len(set(ids)) != len(ids) or any(i in (None, "input") for i in ids):
        raise PipelineError("every node needs a unique id other than 'input'")

    raw = {n["id"]: n for n in defn["nodes"]}
    active = {i for i in ids if _cond(raw[i].get("when"), known_params)}
    nodes: dict[str, Node] = {}
    for i in ids:
        if i not in active:
            continue
        n = raw[i]
        spec = STEPS.get(n.get("step", ""))
        if spec is None:
            raise PipelineError(f"node '{i}': step '{n.get('step')}' is not registered")
        if "step_version" in n and n["step_version"] != spec.version:
            raise PipelineError(f"node '{i}': needs {spec.id} version {n['step_version']}, registered is {spec.version}")
        try:
            cfg = spec.check_config(_params_into(n.get("config", {}), known_params))
        except ValueError as e:
            raise PipelineError(f"node '{i}': {e}") from None
        fe = n.get("foreach")
        if bool(fe) != bool(spec.fan_out):
            raise PipelineError(f"node '{i}': step {spec.id} {'runs once per item and needs' if spec.fan_out else 'cannot take'} a foreach")
        if fe:
            if fe.get("from") not in spec.inputs or fe.get("list") != spec.fan_out:
                raise PipelineError(f"node '{i}': foreach must read list '{spec.fan_out}' from one of its inputs")
        unknown = set(n.get("in", {})) - set(spec.inputs)
        if unknown:
            raise PipelineError(f"node '{i}': step {spec.id} has no input(s) {sorted(unknown)}")
        wired = {}
        for slot, t in spec.inputs.items():
            ref = n.get("in", {}).get(slot)
            if ref is None:
                if is_optional(t):
                    continue
                raise PipelineError(f"node '{i}': required input '{slot}' ({t}) is not connected")
            src, _, out = ref.partition(".")
            wired[slot] = (src, out)
        outputs = {k: (base_type(v) + "[]" if fe else v) for k, v in spec.outputs.items()}
        nodes[i] = Node(i, spec.id, spec.version, wired, cfg, fe, outputs)

    # resolve references and types
    for n in list(nodes.values()):
        spec = STEPS[n.step]
        for slot, (src, out) in list(n.inputs.items()):
            want = spec.inputs[slot]
            if src == "input":
                if out not in defn["inputs"]:
                    raise PipelineError(f"node '{n.id}': pipeline has no input '{out}'")
                have = defn["inputs"][out]
            elif src in nodes:
                if out not in nodes[src].outputs:
                    raise PipelineError(f"node '{n.id}': node '{src}' has no output '{out}'")
                have = nodes[src].outputs[out]
            elif src in raw:          # switched off by a condition
                if is_optional(want):
                    del n.inputs[slot]
                    continue
                raise PipelineError(f"node '{n.id}': needs '{src}.{out}', but '{src}' is switched off by its condition")
            else:
                raise PipelineError(f"node '{n.id}': input '{slot}' refers to unknown node '{src}'")
            if base_type(have) != base_type(want):
                raise PipelineError(f"node '{n.id}': input '{slot}' wants {base_type(want)}, gets {base_type(have)} from {src}.{out}")
            if is_list(have) and not is_list(want):
                raise PipelineError(f"node '{n.id}': input '{slot}' takes one {base_type(want)}, but {src}.{out} is a list")
            if is_list(want) and not is_list(have):
                raise PipelineError(f"node '{n.id}': input '{slot}' takes a list, but {src}.{out} is a single {base_type(have)}")

    # order (and find cycles)
    order, state = [], {}

    def visit(i, path):
        if state.get(i) == "done":
            return
        if state.get(i) == "busy":
            raise PipelineError("cycle: " + " -> ".join(path + [i]))
        state[i] = "busy"
        for src, _ in nodes[i].inputs.values():
            if src != "input":
                visit(src, path + [i])
        state[i] = "done"
        order.append(nodes[i])
    for i in ids:
        if i in nodes:
            visit(i, [])
    return Plan(defn["name"], defn["version"], definition_hash(defn), known_params, order, dict(defn["inputs"]))


def _params_into(cfg: dict, params: dict) -> dict:
    """Settings may be written as {"param": name} to take a pipeline parameter."""
    out = copy.deepcopy(cfg)
    for k, v in out.items():
        if isinstance(v, dict) and set(v) == {"param"}:
            if v["param"] not in params:
                raise ValueError(f"setting '{k}' uses unknown parameter '{v['param']}'")
            out[k] = params[v["param"]]
    return out
