"""Exact, inert READY material from a separately authorized local receipt."""
from __future__ import annotations

import base64
import csv
from datetime import datetime
import hashlib
import io
import re
from urllib.parse import urlsplit

from nexaweave_execution.dynamic_bridge_contract import TRANSFER_FIELDS, dynamic_bridge
from nexaweave_execution.paired_checkpoint_options import (
    PAIRED_CHECKPOINT_ROUND, configured_paired_checkpoint_round,
)
from nexaweave_execution.native_seed_contracts import (
    seed_bridge_config_delay, seed_bridge_index, validate_native_seed_plan,
)

from .portable_ready_bundle import SCHEMA_VERSION as READY_VERSION, SELECTED_SCHEMA_VERSION as SELECTED_READY_VERSION
from .portable_ready_bundle import _sha, inspect_ready_bundle
from .research_bundle import (
    BundleError, MAX_ARTIFACT_BYTES, MAX_TEXT_BYTES, MAX_TOTAL_TEXT_BYTES,
    _digest, _fields, _int, _uuid, canonical, decode,
)

KIND = "mirofish_ready_preparation_material"
VERSION = 1
SELECTED_MATERIAL_VERSION = 2
_RECEIPT_VERSION = {
    VERSION: READY_VERSION,
    SELECTED_MATERIAL_VERSION: SELECTED_READY_VERSION,
}
SCOPE = "ready_preparation_material_only"
MAX_MATERIAL_BYTES = MAX_TOTAL_TEXT_BYTES
_MAX_ATTRIBUTE_DEPTH = 32
_MAX_ATTRIBUTE_ITEMS = 1000
_STATE_FIELDS = (
    "simulation_id project_id graph_id enable_twitter enable_reddit status entities_count "
    "profiles_count entity_types profiles_generated config_generated config_reasoning current_round "
    "twitter_status reddit_status created_at updated_at error"
)
_CONFIG_FIELDS = (
    "simulation_id project_id graph_id simulation_requirement time_config agent_configs event_config "
    "twitter_config reddit_config llm_model llm_base_url generated_at generation_reasoning"
)
_TIME_PERIODS = ("peak", "off_peak", "morning", "work")
_TIME_FIELDS = "total_simulation_hours minutes_per_round agents_per_hour_min agents_per_hour_max " + " ".join(
    name + suffix for name in _TIME_PERIODS for suffix in ("_hours", "_activity_multiplier")
)
_AGENT_FIELDS = (
    "agent_id entity_uuid entity_name entity_type activity_level posts_per_hour comments_per_hour "
    "active_hours response_delay_min response_delay_max sentiment_bias stance influence_weight"
)
_TWITTER_FIELDS = ["user_id", "name", "username", "user_char", "description"]
_REDDIT_REQUIRED = set("user_id username name bio persona karma created_at".split())
_REDDIT_OPTIONAL = set("age gender mbti country profession interested_topics".split())
_RESERVED_ATTRIBUTES = frozenset("""
    apikey authorization authheader headers credential credentials password secret token accesstoken
    refreshtoken bearertoken clientsecret privatekey provider modelprovider llmmodel llmbaseurl
    baseurl endpoint providerurl providerconfig modelconfig checkpoint checkpointid checkpointsha256
    checkpointpath native runtime runtimeid runtimesha256 runid runstate execution executionid
    workflowid launchid launchsha256 budget budgetid budgetattemptid attemptid accountid
    spendingauthorized command executable script files path filepath artifactroot
""".split())


def _text(value, maximum, *, blank=False):
    if (type(value) is not str or len(value) > maximum or "\x00" in value
            or (not blank and not value.strip())):
        raise BundleError()


def _texts(values, count, maximum):
    if type(values) is not list or len(values) > count:
        raise BundleError()
    for value in values:
        _text(value, maximum)


def _time(value):
    _text(value, 64)
    datetime.fromisoformat(value)


def _number(value, low, high):
    if type(value) not in (int, float) or not low <= value <= high:
        raise BundleError()


def _hours(values):
    if type(values) is not list or len(values) > 24:
        raise BundleError()
    for hour in values:
        _int(hour, 0, 23)
    if len(set(values)) != len(values):
        raise BundleError()


def _provider_labels(config):
    # Legacy generated files carry provider labels. A bare endpoint is inert
    # provenance here. Refuse credential-bearing or arbitrary URL components.
    model, url = config["llm_model"], config["llm_base_url"]
    if type(model) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{0,128}", model) is None:
        raise BundleError()
    if type(url) is not str or len(url) > 512:
        raise BundleError()
    if not url:
        return
    authority = r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?"
    if re.fullmatch(r"https?://" + authority + r"(?:/(?:api/)?v[0-9]{1,2})?/?", url) is None:
        raise BundleError()
    endpoint = urlsplit(url)
    if endpoint.port is not None and endpoint.port < 1:
        raise BundleError()


def _state(value, identity, platforms):
    _fields(value, _STATE_FIELDS)
    if (any(value[key] != expected for key, expected in identity.items())
            or value["status"] != "ready" or value["error"] is not None
            or value["profiles_generated"] is not True or value["config_generated"] is not True):
        raise BundleError()
    for platform in ("twitter", "reddit"):
        if (value["enable_" + platform] is not (platform in platforms)
                or value[platform + "_status"] != "not_started"):
            raise BundleError()
    _int(value["current_round"], 0, 0)
    count = value["profiles_count"]
    _int(count, 1, 100)
    _int(value["entities_count"], count, count)
    _texts(value["entity_types"], 100, 64)
    _text(value["config_reasoning"], MAX_TEXT_BYTES, blank=True)
    _time(value["created_at"])
    _time(value["updated_at"])
    return count


def portable_execution_controls(config, platforms, count):
    """Invert feed_policy.freeze exactly. Imported controls never imply permission."""
    import copy
    if "execution_controls" not in config:
        if "feed_policy_version" in config:
            raise BundleError()
        return None
    value = copy.deepcopy(config["execution_controls"])
    fields = "schema_version recommendation_presets initial_follows agent_activity"
    if type(value) is dict and "positive_quota_floor" in value:
        if value["positive_quota_floor"] is not True:
            raise BundleError()
        fields += " positive_quota_floor"
    _fields(value, fields)
    _int(value["schema_version"], 1, 1)
    if PAIRED_CHECKPOINT_ROUND in config:
        raise BundleError()
    value["ranked"] = "feed_policy_version" in config
    if value["ranked"]:
        _int(config["feed_policy_version"], 1, 1)
    presets = {"twitter": ("balanced_random", "following_only"),
               "reddit": ("compact_popularity", "broad_popularity")}
    for key in ("recommendation_presets", "initial_follows"):
        if type(value[key]) is not dict or set(value[key]) - set(platforms):
            raise BundleError()
    for platform, name in value["recommendation_presets"].items():
        if name not in presets[platform]:
            raise BundleError()
    for edges in value["initial_follows"].values():
        seen = set()
        if type(edges) is not list or len(edges) > 1000:
            raise BundleError()
        for edge in edges:
            _fields(edge, "follower_agent_id followee_agent_id")
            pair = (edge["follower_agent_id"], edge["followee_agent_id"])
            for actor in pair:
                _int(actor, 0, count-1)
            if pair in seen or pair[0] == pair[1]:
                raise BundleError()
            seen.add(pair)
    seen = set()
    if type(value["agent_activity"]) is not list:
        raise BundleError()
    for item in value["agent_activity"]:
        if type(item) is not dict or set(item) - {"agent_id","activity_probability","timezone_offset_minutes","active_hours"}:
            raise BundleError()
        _int(item["agent_id"], 0, count-1)
        if item["agent_id"] in seen:
            raise BundleError()
        seen.add(item["agent_id"])
        _int(item.get("timezone_offset_minutes", 0), -720, 840)
        hours = item.get("active_hours", [])
        if type(hours) is not list or len(set(hours)) != len(hours):
            raise BundleError()
        for hour in hours:
            _int(hour, 0, 23)
        if "activity_probability" in item:
            p = item.pop("activity_probability")
            _number(p, 0, 1)
            percent = round(p * 100)
            if percent / 100 != p:
                raise BundleError()
            item["probability_percent"] = percent
    return value


def _config(value, identity, platforms, count, max_rounds):
    fields = _CONFIG_FIELDS
    for key in (*TRANSFER_FIELDS, PAIRED_CHECKPOINT_ROUND, "execution_controls", "feed_policy_version"):
        if key in value:
            fields += " " + key
    _fields(value, fields)
    portable_execution_controls(value, platforms, count)
    if any(value[key] != expected for key, expected in identity.items()):
        raise BundleError()
    _provider_labels(value)
    _text(value["simulation_requirement"], 8192)
    _text(value["generation_reasoning"], MAX_TEXT_BYTES, blank=True)
    _time(value["generated_at"])
    time = value["time_config"]
    _fields(time, _TIME_FIELDS)
    _int(time["total_simulation_hours"], 1, 8760)
    _int(time["minutes_per_round"], 1, 1440)
    _int(time["agents_per_hour_min"], 1, 100)
    _int(time["agents_per_hour_max"], time["agents_per_hour_min"], 100)
    for period in _TIME_PERIODS:
        _hours(time[period + "_hours"])
        _number(time[period + "_activity_multiplier"], 0, 10)

    actors = value["agent_configs"]
    if type(actors) is not list or len(actors) != count:
        raise BundleError()
    names = {}
    for index, actor in enumerate(actors):
        _fields(actor, _AGENT_FIELDS)
        _int(actor["agent_id"], index, index)
        actor_id = _uuid(actor["entity_uuid"])
        if actor_id in names:
            raise BundleError()
        for key in ("entity_name", "entity_type", "stance"):
            _text(actor[key], 1024)
        names[actor_id] = actor["entity_name"]
        _hours(actor["active_hours"])
        _int(actor["response_delay_min"], 0, 1_000_000)
        _int(actor["response_delay_max"], actor["response_delay_min"], 1_000_000)
        for key in ("activity_level", "posts_per_hour", "comments_per_hour", "influence_weight"):
            _number(actor[key], 0, 1_000_000)
        _number(actor["sentiment_bias"], -1, 1)

    event = value["event_config"]
    _fields(event, "initial_posts scheduled_events hot_topics narrative_direction")
    if type(event["scheduled_events"]) is not list or event["scheduled_events"]:
        raise BundleError()
    _texts(event["hot_topics"], 1000, MAX_TEXT_BYTES)
    _text(event["narrative_direction"], MAX_TEXT_BYTES, blank=True)
    seeds = validate_native_seed_plan(value)
    for post in event["initial_posts"]:
        _fields(post, "poster_agent_id poster_type content")
        _text(post["poster_type"], 1024)
        _text(post["content"], MAX_TEXT_BYTES)
    seed_bridge_index(value, platforms, len(seeds))
    seed_bridge_config_delay(value, platforms, max_rounds, seed_count=len(seeds))
    configured_paired_checkpoint_round(value, platforms, max_rounds)
    if "dynamic_bridge" in value:
        dynamic_bridge(value["dynamic_bridge"], platforms, max_rounds=max_rounds,
                       actor_count=count, config=value)

    for platform in ("twitter", "reddit"):
        config = value[platform + "_config"]
        if platform not in platforms:
            if config is not None:
                raise BundleError()
            continue
        _fields(config, "platform recency_weight popularity_weight relevance_weight viral_threshold echo_chamber_strength")
        if config["platform"] != platform:
            raise BundleError()
        _int(config["viral_threshold"], 1, 1_000_000)
        for key in ("recency_weight", "popularity_weight", "relevance_weight", "echo_chamber_strength"):
            _number(config[key], 0, 1)
    return list(names.values()), set(names)


def _ids(values):
    if type(values) is not list or len(values) > 1000:
        raise BundleError()
    for value in values:
        _uuid(value)


def _grounding_attributes(value, depth=0):
    # decode() already checks JSON number magnitude, UTF-8 and the file envelope.
    if depth > _MAX_ATTRIBUTE_DEPTH:
        raise BundleError()
    if type(value) is dict:
        if len(value) > _MAX_ATTRIBUTE_ITEMS:
            raise BundleError()
        for key, item in value.items():
            _text(key, 256)
            if re.sub(r"[^a-z0-9]", "", key.casefold()) in _RESERVED_ATTRIBUTES:
                raise BundleError()
            _grounding_attributes(item, depth + 1)
    elif type(value) is list:
        if len(value) > _MAX_ATTRIBUTE_ITEMS:
            raise BundleError()
        for item in value:
            _grounding_attributes(item, depth + 1)
    elif type(value) is str:
        _text(value, MAX_TEXT_BYTES, blank=True)
    elif type(value) not in (int, float, bool, type(None)):
        raise BundleError()


def _grounding(value, actor_ids):
    if type(value) is not dict or set(value) != actor_ids:
        raise BundleError()
    for key, node in value.items():
        _fields(node, "source_entity_uuid labels summary attributes episode_ids evidence_ids facts")
        if node["source_entity_uuid"] != key or type(node["attributes"]) is not dict:
            raise BundleError()
        _texts(node["labels"], 50, 64)
        _text(node["summary"], MAX_TEXT_BYTES, blank=True)
        _ids(node["episode_ids"])
        _ids(node["evidence_ids"])
        _grounding_attributes(node["attributes"])
        facts = node["facts"]
        if type(facts) is not list:
            raise BundleError()
        for fact in facts:
            _fields(fact, "edge_uuid fact episode_ids evidence_ids")
            _uuid(fact["edge_uuid"])
            _text(fact["fact"], MAX_TEXT_BYTES, blank=True)
            _ids(fact["episode_ids"])
            _ids(fact["evidence_ids"])


def _twitter(raw, names):
    rows = csv.reader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
    if next(rows, None) != _TWITTER_FIELDS:
        raise BundleError()
    profiles, handles = [], set()
    for index, row in enumerate(rows):
        if len(row) != len(_TWITTER_FIELDS) or index >= len(names) or row[:2] != [str(index), names[index]]:
            raise BundleError()
        for value in row[2:]:
            _text(value, MAX_TEXT_BYTES)
        if row[2] in handles:
            raise BundleError()
        handles.add(row[2])
        profiles.append(row)
    if len(profiles) != len(names):
        raise BundleError()
    return profiles


def _reddit(value, names):
    if type(value) is not list or len(value) != len(names):
        raise BundleError()
    handles = set()
    for index, row in enumerate(value):
        if (type(row) is not dict or not _REDDIT_REQUIRED <= set(row) <= (_REDDIT_REQUIRED | _REDDIT_OPTIONAL)
                or row["name"] != names[index]):
            raise BundleError()
        _int(row["user_id"], index, index)
        _int(row["karma"], 0, 1_000_000_000)
        _time(row["created_at"])
        for key in ("username", "bio", "persona", "gender", "mbti", "country", "profession"):
            if key in row:
                _text(row[key], MAX_TEXT_BYTES)
        if "age" in row:
            _int(row["age"], 0, 150)
        if "interested_topics" in row:
            _texts(row["interested_topics"], 1000, MAX_TEXT_BYTES)
        if row["username"] in handles:
            raise BundleError()
        handles.add(row["username"])


def _validate_files(ready, blobs):
    project = ready["project"]
    receipt = ready["receipt"]
    platforms = ready["preparation"]["platforms"]
    identity = {"simulation_id": receipt["simulation_id"], "project_id": project["project_id"],
                "graph_id": project["display_graph_id"]}
    count = _state(decode(blobs["state.json"]), identity, platforms)
    names, actor_ids = _config(
        decode(blobs["simulation_config.json"]), identity, platforms, count,
        ready["preparation"]["max_rounds"],
    )
    _grounding(decode(blobs["source_grounding.json"]), actor_ids)
    twitter = _twitter(blobs["twitter_profiles.csv"], names) if "twitter" in platforms else None
    reddit = decode(blobs["reddit_profiles.json"]) if "reddit" in platforms else None
    if "reddit" in platforms:
        _reddit(reddit, names)
    if twitter is not None and reddit is not None:
        for row, profile in zip(twitter, reddit):
            bio, persona = profile["bio"], profile["persona"]
            character = bio if persona == bio else f"{bio} {persona}"
            expected = [profile["username"], character.replace("\n", " ").replace("\r", " "),
                        bio.replace("\n", " ").replace("\r", " ")]
            if row[2:] != expected:
                raise BundleError()


def _chunk(raw):
    encoded = base64.b64encode(raw).decode("ascii")
    return [encoded[i:i + MAX_TEXT_BYTES] for i in range(0, len(encoded), MAX_TEXT_BYTES)]


def _unchunk(chunks, size):
    encoded_length = 4 * ((size + 2) // 3)
    count = (encoded_length + MAX_TEXT_BYTES - 1) // MAX_TEXT_BYTES
    if type(chunks) is not list or len(chunks) != count:
        raise BundleError()
    for index, chunk in enumerate(chunks):
        expected = min(MAX_TEXT_BYTES, encoded_length - index * MAX_TEXT_BYTES)
        if type(chunk) is not str or len(chunk) != expected or not chunk.isascii():
            raise BundleError()
    encoded = "".join(chunks).encode("ascii")
    content = base64.b64decode(encoded, validate=True)
    if len(content) != size or base64.b64encode(content) != encoded:
        raise BundleError()
    return content


def _manifest(ready):
    manifest = ready["receipt"]["files"]
    if sum(pin["size"] for pin in manifest) > MAX_MATERIAL_BYTES:
        raise BundleError()
    return manifest


def _inspect(raw, expected_sha256):
    value = decode(raw)
    _fields(value, "schema_version kind payload payload_sha256")
    version = value["schema_version"]
    if type(version) is not int or version not in _RECEIPT_VERSION or value["kind"] != KIND:
        raise BundleError()
    if expected_sha256 is not None:
        _digest(expected_sha256, raw)
    payload = value["payload"]
    _fields(payload, "scope ready files")
    if payload["scope"] != SCOPE:
        raise BundleError()
    summary = inspect_ready_bundle(canonical(payload["ready"]))
    if summary["schema_version"] != _RECEIPT_VERSION[version]:
        raise BundleError()
    ready = payload["ready"]["payload"]
    manifest = _manifest(ready)
    files = payload["files"]
    if type(files) is not list or len(files) != len(manifest):
        raise BundleError()
    blobs = {}
    for member, pin in zip(files, manifest):
        _fields(member, "name content_base64")
        if member["name"] != pin["name"]:
            raise BundleError()
        content = _unchunk(member["content_base64"], pin["size"])
        _digest(pin["sha256"], content)
        blobs[pin["name"]] = content
    _validate_files(ready, blobs)
    _digest(value["payload_sha256"], canonical(payload))
    result = dict(summary, kind=KIND, scope=SCOPE, schema_version=version,
                  ready_receipt_sha256=summary["artifact_sha256"],
                  payload_sha256=value["payload_sha256"], artifact_sha256=hashlib.sha256(raw).hexdigest(),
                  artifact_byte_length=len(raw), artifact_file_bytes_included=True,
                  material_byte_length=sum(pin["size"] for pin in manifest))
    return result, ready, blobs


def _checked_material(raw, expected_sha256):
    try:
        return _inspect(raw, expected_sha256)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OverflowError, csv.Error):
        raise BundleError() from None


def inspect_ready_material(raw, expected_sha256=None):
    """Summarize verified inert bytes without extracting any files."""
    summary, _, _ = _checked_material(raw, expected_sha256)
    return summary


def verify_ready_material(raw, expected_sha256):
    """Return verified provenance and bytes, with a mandatory external exact-file pin."""
    _sha(expected_sha256)
    _, ready, files = _checked_material(raw, expected_sha256)
    return ready, files


def export_ready_material(authorize, read_files):
    """Read through a trusted owned-root callback bracketed by live authorization."""
    companion = authorize()
    summary = inspect_ready_bundle(companion)
    ready = decode(companion)
    manifest = _manifest(ready["payload"])
    blobs = read_files(ready["payload"]["receipt"]["simulation_id"], manifest)
    if type(blobs) is not dict or set(blobs) != {pin["name"] for pin in manifest}:
        raise BundleError()
    files = []
    for pin in manifest:
        name = pin["name"]
        raw = blobs[name]
        if type(raw) is not bytes or len(raw) != pin["size"]:
            raise BundleError()
        _digest(pin["sha256"], raw)
        files.append({"name": name, "content_base64": _chunk(raw)})
    payload = {"scope": SCOPE, "ready": ready, "files": files}
    # Preserve the published whole-document bytes and bind selected material
    # to the selected receipt version.
    version = SELECTED_MATERIAL_VERSION if summary["schema_version"] == SELECTED_READY_VERSION else VERSION
    raw = canonical({"schema_version": version, "kind": KIND, "payload": payload,
                     "payload_sha256": hashlib.sha256(canonical(payload)).hexdigest()})
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise BundleError()
    inspect_ready_material(raw)
    if authorize() != companion:
        raise BundleError("bundle_denied")
    return raw
