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
<key>com.apple.security.cs.disable-library-validation</key><true/>
<key>com.apple.security.cs.allow-dyld-environment-variables</key><true/>
</dict></plist>
XML

while IFS= read -r file; do
    if file -b "$file" | grep -q Mach-O; then
        chmod u+wx "$file"
        vtool -arch arm64 -set-build-version 7 14.0 16.0 -replace -output "$file" "$file"
        codesign -f -s - -o runtime --entitlements ent.xml "$file"
    fi
done < <(find jre -type f)

"$JAVA_HOME/bin/javac" -nowarn --release 8 -d classes "$here/Smoke.java"

java() {
    xcrun simctl spawn booted "$work/jre/bin/java" "$@"
}

echo "== JIT build, expected to fail"
if java -Xmx256m -cp "$work/classes" Smoke > jit.log 2>&1; then
    echo "It started, so this check cannot prove anything"
    cat jit.log
    exit 1
fi
tail -5 jit.log || true

echo "== Zero build"
java -zero -XX:+UseSerialGC -Xmx512m -cp "$work/classes" Smoke | tee zero.log
grep -q PASSED zero.log
