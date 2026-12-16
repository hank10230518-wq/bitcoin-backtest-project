"""Serve the simulation UI on loopback only, and open it in the default browser."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import webbrowser
from urllib.request import urlopen


def main():
    directory = Path(__file__).resolve().parent / 'web'
    handler = partial(SimpleHTTPRequestHandler, directory=str(directory))
    url = 'http://127.0.0.1:8615/'
    try:
        server = ThreadingHTTPServer(('127.0.0.1', 8615), handler)
    except OSError:
        with urlopen(url + 'config.json', timeout=3) as response:
            if response.read() != (directory / 'config.json').read_bytes():
                raise RuntimeError('Port 8615 is already in use.')
        webbrowser.open(url)
        return
    with server:
        print(f'BTC LAB 15m | {url}', flush=True)
        print('Keep this window open. Press Ctrl+C to stop the local dashboard.', flush=True)
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()

