package de.kwoo.shion.patches.photos

import app.morphe.patcher.patch.Compatibility
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.patch.resourcePatch
import app.morphe.patcher.patch.stringOption
import de.kwoo.shion.patches.identity.rewriteLiveStrings
import de.kwoo.shion.patches.identity.ManifestIdentity

private lateinit var manifestIdentity: ManifestIdentity
private var targetPackageValue = TARGET_PACKAGE
private var upstreamPackageValue = UPSTREAM_PACKAGE

private val photosManifestIdentity = resourcePatch {
    execute {
        document("AndroidManifest.xml").use { document ->
            manifestIdentity = normalizePhotos(document, targetPackageValue, upstreamPackageValue)
        }
    }
}

val photosIdentityPatch = bytecodePatch(
    name = "KnitPhotos distribution identity",
    description = "Owns KnitPhotos package, declared manifest identities and linked Mars runtime identities.",
    default = false,
) {
    // Include known functional-patch outputs: this is a separate invocation over an already patched APK.
    compatibleWith(*PHOTOS_PACKAGES.map { Compatibility(it, "KnitPhotos") }.toTypedArray())
    dependsOn(photosManifestIdentity)

    val targetPackage by stringOption(
        key = "targetPackage", default = TARGET_PACKAGE, title = "Distribution package",
        description = "Stable KnitPhotos install package", required = true,
    ) { it == TARGET_PACKAGE }
    val upstreamPackage by stringOption(
        key = "upstreamPackage", default = UPSTREAM_PACKAGE, title = "Upstream package",
        description = "Original Photos package before functional patching", required = true,
    ) { it == UPSTREAM_PACKAGE }

    // Dependency execution comes before this patch. Options are fixed to this single Kushion app,
    // so the manifest dependency can use the same explicit contract even with no options supplied.
    execute {
        check(targetPackage == targetPackageValue && upstreamPackage == upstreamPackageValue)
        rewriteLiveStrings(manifestIdentity::runtimeReplacement)
    }
}
