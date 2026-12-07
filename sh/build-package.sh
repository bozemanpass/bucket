#!/bin/bash
set -e
mkdir -p ./build
./sh/make-release-tag.sh > ./bucket/version.txt
uvx shiv -c bucket -o build/bucket .
