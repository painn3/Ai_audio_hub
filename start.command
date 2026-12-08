#!/bin/bash
set -e

cd "$(dirname "$0")"

PYTHON_CMD=""
for candidate in \
    python3.11 \
    /opt/homebrew/opt/python@3.11/bin/python3.11 \
    /usr/local/opt/python@3.11/bin/python3.11 \
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11 \
    python3.10 \
    /opt/homebrew/opt/python@3.10/bin/python3.10 \
    /usr/local/opt/python@3.10/bin/python3.10 \
    /Library/Frameworks/Python.framework/Versions/3.10/bin/python3.10 \
    python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 10), (3, 11)) else 1)' >/dev/null 2>&1; then
        PYTHON_CMD="$(command -v "$candidate")"
        break
    fi
done

if [ -z "$PYTHON_CMD" ]; then
    echo "Python 3.10 or 3.11 was not found. Python 3.14 is not supported by this project."
    echo "If you use Homebrew, run: brew install python@3.11"
    echo "Otherwise install Python 3.11 from python.org, then run this file again."
    read -r -p "Press Enter to close..."
    exit 1
fi

if [ -d ".venv" ] && [ ! -x ".venv/bin/python" ]; then
    echo "The existing .venv is not a macOS Python environment."
    echo "Close this window, delete only the .venv folder in the project, and run start.command again."
    read -r -p "Press Enter to close..."
    exit 1
fi

if [ -x ".venv/bin/python" ] &&
    ! ".venv/bin/python" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] in ((3, 10), (3, 11)) else 1)' >/dev/null 2>&1; then
    echo "The existing .venv was created with an unsupported Python version."
    echo "Close this window, delete only the .venv folder in the project, and run start.command again."
    read -r -p "Press Enter to close..."
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "Creating the project's Python environment..."
    "$PYTHON_CMD" -m venv .venv
fi

echo "Installing or checking required packages. This may take several minutes the first time..."
".venv/bin/python" -m pip install --upgrade pip
".venv/bin/python" -m pip install -r requirements.txt

echo "Opening the app at http://127.0.0.1:8000"
open "http://127.0.0.1:8000"
".venv/bin/python" app.py &
SERVER_PID=$!

stop_server() {
    if [ -n "$SERVER_PID" ]; then
        kill -TERM "$SERVER_PID" 2>/dev/null || true
        wait "$SERVER_PID" 2>/dev/null || true
        SERVER_PID=""
    fi
}

trap 'stop_server; exit 130' INT
trap stop_server TERM EXIT

echo "Press Q to stop the server."
while true; do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
        if wait "$SERVER_PID"; then
            SERVER_PID=""
            exit 0
        else
            status=$?
            SERVER_PID=""
            exit "$status"
        fi
    fi

    if IFS= read -r -n 1 -s -t 1 key && [[ "$key" == [qQ] ]]; then
        echo
        stop_server
        echo "Server stopped."
        exit 0
    fi
done
