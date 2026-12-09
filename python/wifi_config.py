"""Strict Wi-Fi wire validation and redacted state; no network backend here."""
import json
import re
import subprocess
import select

# bopOS does not manage the Wi-Fi country (the router's domain is its own; Bob,
# 2026-11-24). A v1.0.0 node still requires a two-letter `country` in the
# request and re-sets the domain when it differs from its own, so the dashboard
# echoes back the code such a node last reported. Nothing else reads it.
LEGACY_COUNTRY = re.compile(r"[A-Z]{2}\Z")

HELPER = "/usr/local/sbin/bopos-set-wifi"
# How long the node waits for the helper to activate after its receipt. The
# helper's handover bounds sit under it (bopos-set-wifi ACTIVATE_SECONDS).
ACTIVATION_WAIT_SECONDS = 120
# The helper's fixed stderr lines after the receipt. Only an exact match reaches
# the node's journal: anything else the helper might write is dropped unread.
HELPER_NOTES = frozenset({
    "bopos-set-wifi: handover failed; old profile restored",
    "bopos-set-wifi: handover failed; old profile not restored",
    "bopos-set-wifi: replacement inactive after delete",
})


def ssid(value):
    if not isinstance(value, str):
        raise ValueError("invalid")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeError:
        raise ValueError("invalid") from None
    if not 1 <= length <= 32:
        raise ValueError("invalid")
    return value


def legacy_country(value):
    """The country a v1.0.0 node reports, or None (a current node reports none)."""
    if isinstance(value, dict) and value.get("managed") is True:
        country = value.get("country")
        if isinstance(country, str) and LEGACY_COUNTRY.match(country):
            return country
    return None


def validate(value, existing=None):
    """A request carries `networks`, plus an optional `country` that is ignored.

    The country stays accepted so a v1.0.0 dashboard can still address a current
    node. It is never kept: the result holds only the networks.
    """
    if (not isinstance(value, dict) or "networks" not in value
            or set(value) - {"country", "networks"}):
        raise ValueError("invalid")
    if "country" in value and not isinstance(value["country"], str):
        raise ValueError("invalid")
    if not isinstance(value["networks"], list):
        raise ValueError("invalid")
    result, seen = [], set()
    for row in value["networks"]:
        if not isinstance(row, dict) or set(row) != {"ssid", "hidden", "enabled", "psk"}:
            raise ValueError("invalid")
        name = ssid(row["ssid"])
        if name in seen or type(row["hidden"]) is not bool or type(row["enabled"]) is not bool:
            raise ValueError("invalid")
        secret = row["psk"]
        if secret is not None and (not isinstance(secret, str) or not 8 <= len(secret) <= 63
                                  or any(ord(c) < 32 or ord(c) > 126 for c in secret)):
            raise ValueError("invalid")
        if secret is None and existing is not None and name not in existing:
            raise ValueError("invalid")
        seen.add(name)
        result.append(dict(ssid=name, hidden=row["hidden"], enabled=row["enabled"], psk=secret))
    if not any(row["enabled"] for row in result):
        raise ValueError("invalid")
    return {"networks": result}


def metadata(config):
    return {"networks": [
        {key: row[key] for key in ("ssid", "hidden", "enabled")}
        for row in config["networks"]]}


def clean_list(value):
    """Stored authoring list may be empty; never retain extra fields/secrets.

    Files written before the country was dropped still carry one; it is ignored.
    """
    if not isinstance(value, dict) or not isinstance(value.get("networks"), list):
        return {"networks": []}
    rows = value["networks"]
    cleaned, seen = [], set()
    for row in rows:
        try:
            name = ssid(row.get("ssid"))
            if name in seen or type(row.get("hidden")) is not bool or type(row.get("enabled")) is not bool:
                raise ValueError("invalid")
        except (ValueError, AttributeError):
            return {"networks": []}
        seen.add(name)
        cleaned.append({"ssid": name, "hidden": row["hidden"], "enabled": row["enabled"]})
    return {"networks": cleaned}


# v1.0.0 dashboards require a stored `country` and show an empty Wi-Fi list
# without one, so every stored list carries one until the next major release.
# A file that already has a country keeps it (a v1.0.0 dashboard opening it
# would otherwise read this placeholder as a real choice and push it); a file
# with none gets the placeholder. Nothing reads it: no node or dashboard of
# this release sends, shows, compares or acts on it (Bob, 2026-11-24).
STORED_PLACEHOLDER_COUNTRY = "GB"


def stored_country(value):
    """The two-letter country a loaded Wi-Fi list carries, or None."""
    country = value.get("country") if isinstance(value, dict) else None
    return country if isinstance(country, str) and LEGACY_COUNTRY.match(country) else None


def stored_list(value, country=None):
    """The list as written to a project file: the authoring list plus a country.

    `country` is the one the file was loaded with, if any; without it the
    placeholder is written.
    """
    return dict(clean_list(value), country=stored_country({"country": country})
                or STORED_PLACEHOLDER_COUNTRY)


def redacted(value):
    """Project a helper/node observation onto the exact public Wi-Fi schema.

    A country in the observation (a v1.0.0 node sends one) is dropped.
    """
    if not isinstance(value, dict) or value.get("managed") is not True:
        return {"managed": False}
    try:
        active = value["active"]
        if active is not None:
            ssid(active)
        rows, seen = [], set()
        if not isinstance(value["networks"], list) or not isinstance(value["unmanaged"], list):
            raise ValueError("invalid")
        for row in value["networks"]:
            name = ssid(row["ssid"])
            if name in seen or any(type(row[key]) is not bool for key in ("hidden", "enabled", "secret")):
                raise ValueError("invalid")
            seen.add(name)
            rows.append({key: row[key] for key in ("ssid", "hidden", "enabled", "secret")})
        return {"managed": True, "active": active,
                "networks": rows, "unmanaged": [ssid(name) for name in value["unmanaged"]]}
    except (ValueError, KeyError, TypeError):
        return {"managed": False}


def helper_status(helper=HELPER):
    try:
        result = subprocess.run(["sudo", "-n", helper, "--status"],
                                capture_output=True, text=True, timeout=3)
        if result.returncode == 0:
            return redacted(json.loads(result.stdout))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {"managed": False}


def apply(payload, helper=HELPER, receipt=None):
    """Save configuration; an optional receipt callback runs before NM reload.

    The privileged helper flushes one redacted JSON line, then waits for EOF
    on stdin. Keep the pipe open until the node has sent its OSC receipt.
    """
    def finish(status, phase, state):
        if receipt is not None:
            receipt(status, phase, state)
        return status, phase, state

    try:
        config = validate(json.loads(payload))
    except (ValueError, TypeError):
        return finish("err", "invalid", {"managed": False})
    observed = helper_status(helper)
    if not observed["managed"]:
        return finish("err", "unavailable", observed)
    try:
        config = validate(config, {row["ssid"] for row in observed["networks"] if row["secret"]}
                          | set(observed["unmanaged"]))
    except ValueError:
        return finish("err", "invalid", observed)
    try:
        if receipt is not None:
            return _apply_with_receipt(config, helper, observed, finish)
        result = subprocess.run(["sudo", "-n", helper], input=json.dumps(config),
                                capture_output=True, text=True, timeout=15)
        phase = {0: "applied", 2: "invalid", 3: "unavailable"}.get(result.returncode, "failed")
        state = redacted(json.loads(result.stdout))
        if phase == "applied" and not state["managed"]:
            phase = "failed"
        return finish("ok" if phase == "applied" else "err", phase, state)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return finish("err", "failed", observed)


def _apply_with_receipt(config, helper, observed, finish):
    with subprocess.Popen(["sudo", "-n", helper], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True) as process:
        try:
            process.stdin.write(json.dumps(config) + "\n")
            process.stdin.flush()
            if not select.select([process.stdout], [], [], 15)[0]:
                raise subprocess.TimeoutExpired(helper, 15)
            # A redacted response can exceed the request limit: it also lists
            # all saved unmanaged SSIDs. This is the trusted helper's pipe.
            state = redacted(json.loads(process.stdout.readline()))
            if state["managed"]:
                # A managed first line means profiles are saved successfully.
                # Do not let the helper see EOF until sendto has completed.
                result = finish("ok", "applied", state)
                process.stdin.close()
                try:
                    code = process.wait(timeout=ACTIVATION_WAIT_SECONDS)
                except subprocess.TimeoutExpired:
                    # The applied receipt confirms persisted profiles. Loading
                    # is deliberately later and cannot change that receipt.
                    process.kill()
                    process.wait()
                    print("Wi-Fi helper killed after %d s" % ACTIVATION_WAIT_SECONDS, flush=True)
                    return result
                if code:
                    # The receipt is out; the node's journal is where this goes
                    # (4: handover failed, old profile kept; 5: replacement lost).
                    print("Wi-Fi helper exited %d" % code, flush=True)
                    for line in process.stderr.read(4096).splitlines():
                        if line in HELPER_NOTES:
                            print(line, flush=True)
                return result
            process.stdin.close()
            code = process.wait(timeout=15)
            phase = {2: "invalid", 3: "unavailable"}.get(code, "failed")
            return finish("err", phase, observed)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
