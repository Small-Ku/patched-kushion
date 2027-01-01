"""Generate test-only binding strings from the patch-time source of truth."""
from pathlib import Path
import re
import sys

profile, destination = sys.argv[1:]
column = {"7.99": 1, "8.3": 2, "8.4-arm64": 3}[profile]
root = Path("kushion-patches")
table = (root / "patches/src/main/kotlin/de/kwoo/shion/patches/photos/PhotosNativeBindings.kt").read_text()
rows = [line.split() for line in table.split('"""')[1].strip().splitlines()]
bindings = {row[0]: row[column] for row in rows}
destination = Path(destination)
destination.mkdir(parents=True, exist_ok=True)
extension = root / "extensions/photos-account-backup/src/main/java/de/kwoo/shion/extension/photos"
source = (extension / "NativeBindings.java").read_text()
marker = "__KUSHION_PHOTOS_NATIVE_BINDINGS__"
assert source.count(marker) == 1
(destination / "NativeBindings.java").write_text(
    source.replace(marker, ";".join(f"{key}={value}" for key, value in bindings.items())))
# Test each supported native class/method shape through the exact reflection path.
# These are synthetic fakes, not extracted app code.
fixtures = Path("tests/fixtures/photos-account-backup")
for filename in ("NativeBackupFakes.java", "BackupAccountFollowerTest.java"):
    text = (fixtures / filename).read_text()
    if profile == "8.3":
        for old, new in (
            ("public boolean h() {return modern;}", "public boolean g() {return modern;}"),
            ("public unv j(unr mutation,uol logging)", "public unv i(unr mutation,uol logging)"),
            ("public static chxn c(Context ctx)", "public static chxn w(Context ctx)"),
        ):
            if filename == "NativeBackupFakes.java":
                assert text.count(old) == 1
                text = text.replace(old, new)
    if profile == "8.4-arm64" and filename == "NativeBackupFakes.java":
        for old, new in (
            ("public boolean n(int id)", "public boolean p(int id)"),
            ("public unv j(unr mutation,uol logging)", "public unv i(unr mutation,uol logging)"),
            ("public static chxn c(Context ctx)", "public static chxn m(Context ctx)"),
        ):
            assert text.count(old) == 1
            text = text.replace(old, new)
    if column != 1:
        roles = {row[1]: row[column] for row in rows if len(row[1]) > 1 and row[1] != row[column]}
        text = re.sub(r"\b(?:" + "|".join(map(re.escape, roles)) + r")\b",
                      lambda match: roles[match.group(0)], text)
    (destination / filename).write_text(text)
