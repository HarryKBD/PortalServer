#!/bin/bash
cd /Users/keybd/work/PortalServer
/Users/keybd/.local/bin/uv run uvicorn main:app --host 0.0.0.0 --port 8932
