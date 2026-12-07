"""Recorded 12.1.1 Python wrapper contract, not a vendor SDK implementation."""


def read_value(api, controller, key):
    try:
        ok, text = api.SendCommandString(controller, key)
        text = str(text).strip()
        try:
            value = int(text)
        except ValueError:
            value = None
        return {'key': key, 'ok': bool(ok), 'raw': text, 'value': value}
    except Exception as exc:
        return {'key': key, 'ok': False, 'raw': '', 'value': None, 'error': str(exc)}


def action(api, controller, command):
    ok, response = api.SendCommandString(controller, command)
    return bool(ok), str(response)


def bulk_read(api, controller, keys):
    try:
        ok, response = api.SendBulkCommandString(controller, ';'.join(keys))
        if not ok or 'ERR' in response:
            return None
        parts = [item.strip() for item in response.split('>')]
        if len(parts) != len(keys):
            return None
        return [int(item) for item in parts]
    except Exception:
        return None
