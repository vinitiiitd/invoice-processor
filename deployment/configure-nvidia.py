"""Save a developer-supplied NVIDIA key privately and check hosted model access."""
import getpass
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
MODEL = 'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning'
ENDPOINT = 'https://integrate.api.nvidia.com/v1/chat/completions'


def main():
    try:
        key = getpass.getpass('Paste NVIDIA API key, then press Enter (input is hidden): ').strip()
    except (KeyboardInterrupt, EOFError):
        print('\nSetup cancelled.')
        return 1
    if not key.startswith('nvapi-') or len(key) < 25 or any(c.isspace() for c in key):
        print('The pasted value does not look like an NVIDIA API key. Nothing saved.')
        return 1

    folder = ROOT / '.secrets'
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    destination = folder / 'nvidia_api_key'
    if destination.is_symlink():
        print('Secret path is a symlink. Setup stopped.')
        return 1
    if destination.exists():
        if destination.read_text().strip() != key:
            print('A different key already exists. Setup stopped to preserve it.')
            return 1
    else:
        descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(key + '\n')
    # The private parent directory gates host access. Compose bind-mounted
    # secrets must be readable by the API's non-root container UID.
    destination.chmod(0o444)
    print('Key saved privately. Checking NVIDIA model access...')

    payload = {
        'model': MODEL,
        'messages': [{'role': 'user', 'content': 'Reply with the single word OK.'}],
        'max_tokens': 2048,
        'reasoning_budget': 1024,
        'stream': False,
    }
    request = Request(ENDPOINT, data=json.dumps(payload).encode(), headers={
        'Authorization': 'Bearer ' + key,
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    })
    try:
        with urlopen(request, timeout=60) as response:
            result = json.load(response)
    except HTTPError as error:
        explanations = {
            401: 'NVIDIA did not accept the key.',
            403: 'This account/key does not have access to the requested endpoint.',
            404: 'The selected model endpoint was not found.',
            429: 'NVIDIA rate limit reached. Retry later.',
        }
        print(f'HTTP {error.code}. ' + explanations.get(error.code, 'NVIDIA rejected the connection check.'))
        print('The key remains saved privately. Invoice processing has not been enabled.')
        return 1
    except (URLError, TimeoutError, json.JSONDecodeError):
        print('Connection check timed out, failed to connect, or returned an invalid response.')
        print('The key remains saved privately. Retry the setup command to check again.')
        return 1
    choices = result.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0].get('message'), dict):
        print('NVIDIA returned no chat completion. Model access is not confirmed.')
        return 1
    print('NVIDIA connection successful.')
    print('Model: ' + MODEL)
    print('Invoice extraction uses this key when LLM_PROVIDER=nvidia is selected in Compose.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
