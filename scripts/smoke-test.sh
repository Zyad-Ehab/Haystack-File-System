#!/usr/bin/env bash
# End-to-end contract check against the public front end. Run after `compose up`.
#   ./scripts/smoke-test.sh http://192.168.1.20
set -uo pipefail

BASE="${1:-http://localhost}"
TMP="$(mktemp -d)"
PASS=0; FAIL=0

ok()   { PASS=$((PASS+1)); printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m  %s  (%s)\n' "$1" "${2:-}"; }
code() { curl -s -o "$TMP/body" -w '%{http_code}' "$@"; }
jget() { python3 -c "import json,sys;print(json.load(open('$TMP/body')).get('$1',''))" 2>/dev/null; }

echo "target: $BASE"

# 1. health -------------------------------------------------------------------
c=$(code "$BASE/healthz")
[ "$c" = "200" ] && ok "healthz 200" || bad "healthz" "got $c: $(head -c 200 "$TMP/body")"

# 2. upload -------------------------------------------------------------------
python3 - "$TMP/pic.png" <<'PY'
import struct, sys, zlib
def ch(t,d): return struct.pack(">I",len(d))+t+d+struct.pack(">I",zlib.crc32(t+d)&0xffffffff)
w=h=64
raw=b"".join(b"\x00"+bytes((x*4+y*3)%256 for x in range(w*3)) for y in range(h))
open(sys.argv[1],"wb").write(b"\x89PNG\r\n\x1a\n"+ch(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+ch(b"IDAT",zlib.compress(raw,6))+ch(b"IEND",b""))
PY

c=$(code -F "file=@$TMP/pic.png;type=image/png" "$BASE/api/photos")
ID=$(jget id)
if [ "$c" = "201" ] && [ -n "$ID" ]; then
  ok "upload 201 (id ${ID:0:8})"
else
  bad "upload" "got $c: $(head -c 300 "$TMP/body")"
fi

# 3. round trip ---------------------------------------------------------------
if [ -n "${ID:-}" ]; then
  c=$(code "$BASE/api/photos/$ID")
  src=$(sha256sum "$TMP/pic.png" | cut -d' ' -f1)
  dst=$(sha256sum "$TMP/body" | cut -d' ' -f1)
  [ "$c" = "200" ] && [ "$src" = "$dst" ] && ok "read 200, bytes identical" \
    || bad "read" "got $c, sha src=$src dst=$dst"

  ct=$(curl -s -o /dev/null -D - "$BASE/api/photos/$ID" | tr -d '\r' | awk -F': ' 'tolower($1)=="content-type"{print $2}')
  [ "$ct" = "image/png" ] && ok "content-type preserved" || bad "content-type" "got '$ct'"

  etag=$(curl -s -o /dev/null -D - "$BASE/api/photos/$ID" | tr -d '\r' | awk -F': ' 'tolower($1)=="etag"{print $2}' | tr -d '"')
  if [ -n "$etag" ]; then
    c=$(code -H "If-None-Match: \"$etag\"" "$BASE/api/photos/$ID")
    [ "$c" = "304" ] && ok "conditional GET 304" || bad "etag/304" "got $c"
  else
    bad "etag" "no ETag header"
  fi

  c=$(code "$BASE/api/photos/$ID/meta")
  [ "$c" = "200" ] && ok "meta 200" || bad "meta" "got $c"
fi

# 4. rejections ---------------------------------------------------------------
c=$(code "$BASE/api/photos/$(printf '0%.0s' {1..32})")
[ "$c" = "404" ] && ok "unknown id 404" || bad "unknown id" "got $c"

printf 'not an image\n' > "$TMP/bad.txt"
c=$(code -F "file=@$TMP/bad.txt" "$BASE/api/photos")
[ "$c" = "400" ] || [ "$c" = "415" ] && ok "non-image rejected ($c)" || bad "non-image" "got $c"

# 5. internal surface must not be proxied -------------------------------------
c=$(code "$BASE/internal/blobs/1/0/10/0000000000000000")
[ "$c" = "404" ] && ok "internal surface hidden" || bad "internal leak" "got $c"

# 6. delete -------------------------------------------------------------------
if [ -n "${ID:-}" ]; then
  c=$(code -X DELETE "$BASE/api/photos/$ID")
  [ "$c" = "204" ] && ok "delete 204" || bad "delete" "got $c"
  c=$(code "$BASE/api/photos/$ID")
  [ "$c" = "404" ] && ok "gone after delete" || bad "deleted still served" "got $c"
fi

rm -rf "$TMP"
echo
printf 'passed %d, failed %d\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
