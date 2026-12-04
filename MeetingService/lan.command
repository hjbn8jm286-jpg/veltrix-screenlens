#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec ./local.command --lan
