"""Static checks for the ComfyUI 0.4 editor format used by our starters."""
import graphlib
import json

MODELS = {
    "FoundryKlingTextToVideo": "Fal-Kling-V3-Pro",
    "FoundryLTXFastVideo": "Fal-LTX-2.5-Fast",
    "FoundryLTXProVideo": "Fal-LTX-2.5-Pro",
    "FoundryMiniMaxVideo": "Fal-MiniMax-H3-Max",
    "FoundryMiniMaxTurboVideo": "Fal-MiniMax-H3-Max-Turbo",
    "FoundryGPTImageSunburst": "gpt-image-2.5-sunburst",
    "FoundryGPTImageFlare": "gpt-image-2.5-flare",
    "FoundryMAIImage": "MAI-Image-2.7",
    "FoundryMAIImageFlash": "MAI-Image-2.7-Flash",
    "FoundryFluxPro": "FLUX.2-pro",
    "FoundryFluxFlex": "FLUX.2-flex",
    "FoundryGPTSpeech": "gpt-4o-mini-tts",
    "FoundryMAIVoice": "MAI-Voice-2.1",
    "FoundryMAIVoiceFlash": "MAI-Voice-2.1-Flash",
}


def widget_errors(node, schema):
    definitions = schema["input"]["required"]
    values = node.get("widgets_values", [])
    if not isinstance(values, list) or len(values) != len(definitions):
        return ["Expected widgets in order: " + ", ".join(definitions)]
    errors = []
    settings = dict(zip(definitions, values))
    for name, value in settings.items():
        spec = definitions[name]
        kind = spec[0]
        options = spec[1] if len(spec) > 1 else {}
        choices = kind if isinstance(kind, list) else options.get("options")
        if choices is not None and value not in choices:
            errors.append(f"{name} must be one of {choices}")
        elif kind == "STRING" and (not isinstance(value, str) or name in ("prompt", "text") and not value.strip()):
            errors.append(f"Invalid {name} string")
        elif kind == "BOOLEAN" and type(value) is not bool:
            errors.append(f"{name} must be boolean")
        elif kind in ("INT", "FLOAT") and (
            type(value) not in (int, float) or kind == "INT" and type(value) is not int
            or value < options.get("min", value) or value > options.get("max", value)
        ):
            errors.append(f"Invalid {name} number or range")
    if not errors and node["type"].startswith("FoundryLTX"):
        connected = {i["name"] for i in node.get("inputs", []) if i.get("link") is not None}
        if "end_image" in connected and "image" not in connected:
            errors.append("LTX requires a start image when using an end image")
        if (node["type"] == "FoundryLTXFastVideo" and settings["duration"] != "auto"
                and int(settings["duration"]) > 10
                and (int(settings["fps"]) > 25 or settings["resolution"] in ("1440p", "2160p"))):
            errors.append("LTX Fast above 10s requires 720p/1080p and 24/25 FPS")
    return errors


def validate(graph, schemas):
    try:
        if len(json.dumps(graph, allow_nan=False).encode()) > 1024 * 1024:
            return ["Workflow exceeds 1 MiB"]
        if graph["version"] != 0.4 or not isinstance(graph["nodes"], list) or not isinstance(graph["links"], list):
            return ["Use editor JSON version 0.4 with nodes and links arrays"]
        if any(type(graph[key]) is not int or graph[key] < 0 for key in ("last_node_id", "last_link_id")):
            return ["Invalid last_node_id or last_link_id"]
        nodes = {}
        errors = []
        for node in graph["nodes"]:
            nid, name = node["id"], node["type"]
            if type(nid) is not int or nid < 0 or nid in nodes:
                return ["Expected unique non-negative integer node IDs"]
            nodes[nid] = node
            if name not in schemas:
                return [f"Node {nid}: {name} is not installed"]
            for field in ("pos", "size"):
                pair = node[field]
                if isinstance(pair, dict):
                    pair = [pair["0"], pair["1"]]
                if len(pair) != 2 or not all(type(v) in (int, float) for v in pair):
                    errors.append(f"Node {nid}: invalid {field}")
            if name in MODELS:
                errors.extend(f"Node {nid}: {error}" for error in widget_errors(node, schemas[name]))
        if not nodes or graph["last_node_id"] < max(nodes):
            return ["Empty workflow or invalid last_node_id"]

        starts, ends = {}, {}
        order = graphlib.TopologicalSorter()
        for lid, src, out, dst, slot, kind in graph["links"]:
            if (any(type(v) is not int or v < 0 for v in (lid, src, out, dst, slot))
                    or lid in starts or lid > graph["last_link_id"]):
                return ["Invalid link IDs, slots or last_link_id"]
            starts[lid], ends[lid] = (src, out), (dst, slot)
            order.add(dst, src)
            source, target = nodes[src], nodes[dst]
            output, entry = source["outputs"][out], target["inputs"][slot]
            output_type = schemas[source["type"]]["output"][out]
            inputs = schemas[target["type"]]["input"]
            input_type = {**inputs.get("required", {}), **inputs.get("optional", {})}[entry["name"]][0]
            if (entry["link"] != lid or lid not in (output["links"] or [])
                    or any(t not in (kind, "*") for t in (output_type, input_type, entry["type"], output["type"]))):
                errors.append(f"Link {lid}: inconsistent sockets or types")
        order.prepare()
        for nid, node in nodes.items():
            connected = set()
            for i, entry in enumerate(node.get("inputs", [])):
                if entry.get("link") is not None:
                    if entry["name"] in connected or type(entry["link"]) is not int:
                        errors.append(f"Node {nid}: invalid or duplicated input link")
                    connected.add(entry["name"])
                    if ends.get(entry["link"]) != (nid, i):
                        errors.append(f"Node {nid}: dangling input")
            for i, output in enumerate(node.get("outputs", [])):
                ids = output.get("links") or []
                if (not isinstance(ids, list) or len(set(ids)) != len(ids)
                        or any(type(link) is not int or starts.get(link) != (nid, i) for link in ids)):
                    errors.append(f"Node {nid}: dangling output")
            for name, spec in schemas[node["type"]]["input"].get("required", {}).items():
                if spec[0] in ("IMAGE", "VIDEO", "AUDIO", "MASK", "LATENT", "MODEL", "VAE", "CLIP", "CONDITIONING") and name not in connected:
                    errors.append(f"Node {nid}: missing required connection {name}")
        return errors
    except graphlib.CycleError:
        return ["Workflow contains a cycle"]
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError) as exc:
        return [f"Malformed graph, unknown socket or missing field ({type(exc).__name__})"]
