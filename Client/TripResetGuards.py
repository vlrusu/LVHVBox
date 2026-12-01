"""Configuration-driven, fail-closed client-side trip-reset restrictions."""
import json
from pathlib import Path
import re


def load_trip_reset_guards(path):
    policy = json.loads(Path(path).read_text())
    if (not isinstance(policy, dict) or set(policy) != {'schema_version', 'blocked'}
            or type(policy['schema_version']) is not int or policy['schema_version'] != 1
            or not isinstance(policy['blocked'], list)):
        raise ValueError('Expected trip-reset policy schema_version 1 and a blocked list')
    seen = set()
    for rule in policy['blocked']:
        if (not isinstance(rule, dict) or set(rule) != {'psu', 'channels', 'label', 'reason'}
                or not isinstance(rule['psu'], str) or not re.fullmatch(r'psu(?:[0-9]|1[0-7])', rule['psu'])
                or not isinstance(rule['channels'], list) or not rule['channels']
                or any(type(ch) is not int or not 0 <= ch < 12 for ch in rule['channels'])
                or any(not isinstance(rule[k], str) or not rule[k].strip() for k in ('label', 'reason'))):
            raise ValueError('Invalid blocked trip-reset rule')
        for channel in rule['channels']:
            key = (rule['psu'], channel)
            if key in seen:
                raise ValueError('Duplicate blocked PSU/channel in trip-reset policy')
            seen.add(key)
    return policy


def require_trip_reset_allowed(connection, channel):
    # Read at every check, including raw dispatch: a stale cached allow decision
    # must not survive a changed, removed or malformed policy file.
    try:
        path = connection.trip_reset_guards_path
        policy = load_trip_reset_guards(path)
    except (AttributeError, OSError, TypeError, ValueError) as error:
        raise PermissionError('Trip reset disabled: policy unavailable or invalid (%s)' %
                              type(error).__name__) from None
    if type(channel) is int:
        index = channel
    elif isinstance(channel, str) and re.fullmatch(r'[0-9]+', channel):
        index = int(channel)
    else:
        raise PermissionError('Trip reset disabled: invalid channel')
    if not 0 <= index < 12:
        raise PermissionError('Trip reset disabled: invalid channel')
    identities = set()
    for name in (getattr(connection, 'psu_label', ''), getattr(connection, 'host', '')):
        name = str(name).strip().lower().split('.')[0]
        match = re.fullmatch(r'(?:mu2e-trk-)?(psu(?:[0-9]|1[0-7]))', name)
        if match:
            identities.add(match[1])
    if len(identities) > 1 or (policy['blocked'] and not identities):
        raise PermissionError('Trip reset disabled: PSU identity unavailable or conflicting')
    for rule in policy['blocked']:
        if rule['psu'] in identities and index in rule['channels']:
            raise PermissionError('Trip reset blocked: %s / %s HV channel %d; %s' %
                                  (rule['label'], rule['psu'], index, rule['reason']))
