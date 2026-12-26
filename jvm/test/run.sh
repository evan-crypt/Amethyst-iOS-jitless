#!/bin/bash
set -euo pipefail

ver=$1
lib=$2
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
cd "$work"

curl -fsSLO "https://assets.angelauramc.dev/openjdk/ios-arm64/jre$ver-ios-aarch64.zip"
unzip -q "jre$ver-ios-aarch64.zip"
mkdir jre classes
tar xf jre$ver-*.tar.xz -C jre
mkdir -p jre/lib/zero
cp "$lib" jre/lib/zero/
echo '-zero KNOWN' >> jre/lib/jvm.cfg

cat > ent.xml <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>com.apple.security.get-task-allow</key><true/>
</dict></plist>
XML

while IFS= read -r file; do
    if file -b "$file" | grep -q Mach-O; then
        chmod u+wx "$file"
        vtool -arch arm64 -set-build-version 7 14.0 16.0 -replace -output "$file" "$file"
        codesign -f -s - --entitlements ent.xml "$file"
    fi
done < <(find jre -type f)

"$JAVA_HOME/bin/javac" -nowarn --release 8 -d classes "$here/Smoke.java"

# Prints regions
exec_regions() {
    local name=$1
    shift
    xcrun simctl spawn booted "$work/jre/bin/java" "$@" -Dhold=true -Xmx512m \
        -cp "$work/classes" Smoke > "$name.log" 2>&1 &
    local job=$!
    for _ in $(seq 180); do
        grep -q '^HOLD' "$name.log" && break
        kill -0 $job 2>/dev/null || break
        sleep 1
    done
    cat "$name.log" >&2
    local pid
    pid=$(sed -n 's/^HOLD //p' "$name.log")
    vmmap -w "$pid" > "$name.map"
    kill "$pid"
    wait $job 2>/dev/null || true
    if ! grep -q '__TEXT.* r-x/' "$name.map"; then
        echo "Could not read the memory map" >&2
        return 1
    fi
    grep -E ' [r-][w-]x/' "$name.map" | grep -v '^__TEXT' || true
}

echo "== JIT build"
jit=$(exec_regions jit -XX:+UseSerialGC)
echo "$jit" | head -5
if [ -z "$jit" ]; then
    echo "No executable memory found, so this check cannot prove anything"
    exit 1
fi

echo "== Zero build"
zero=$(exec_regions zero -zero -Xint -XX:+UseSerialGC)
grep -q '^PASSED zero' zero.log
if [ -n "$zero" ]; then
    echo "Zero has executable memory:"
    echo "$zero"
    exit 1
fi
echo "Zero has no executable memory"
