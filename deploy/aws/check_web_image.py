"""Start the tested website image on a random local port and check its content."""
import argparse
import subprocess
import time
from urllib.error import URLError

from check_site import check_site


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    container = subprocess.check_output([
        'docker', 'run', '--rm', '--detach', '--publish', '127.0.0.1::80',
        '--env', 'BACKEND_UPSTREAM=127.0.0.1:8000', args.image,
    ], text=True).strip()
    try:
        address = subprocess.check_output(['docker', 'port', container, '80/tcp'], text=True).strip()
        for attempt in range(30):
            try:
                check_site('http://' + address)
                return
            except URLError:
                if attempt == 29:
                    raise
                time.sleep(1)
    finally:
        subprocess.run(['docker', 'stop', container], check=True, stdout=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
