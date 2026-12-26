#!/bin/bash
set -e
xcode=$(ls -d /Applications/Xcode_*.app 2>/dev/null | grep -E 'Xcode_[0-9.]+\.app$' | sort -V | tail -n 1)
xcode=${xcode:-/Applications/Xcode.app}
sudo xcode-select -s "$xcode/Contents/Developer"
xcodebuild -version
