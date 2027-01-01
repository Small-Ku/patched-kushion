package de.kwoo.shion.patches.identity

import app.morphe.patcher.patch.Compatibility
import app.morphe.patcher.patch.bytecodePatch
import app.morphe.patcher.patch.resourcePatch
import com.android.tools.smali.dexlib2.iface.instruction.ReferenceInstruction
import com.android.tools.smali.dexlib2.iface.reference.MethodReference
import com.android.tools.smali.dexlib2.iface.reference.StringReference

private lateinit var active: Pair<GoogleDistributionIdentity, Boolean>

private val googleIdentityResources = resourcePatch {
    execute {
        document("AndroidManifest.xml").use { active = normalizeGoogleManifest(it) }
        val (identity) = active
        val resources = get("res")
        // Morphe Settings emits explicit android:targetPackage values in
        // preference XML. Rewrite those as well as manifest and DEX references.
        for (file in resources.walkTopDown().filter { it.isFile && it.extension == "xml" }) {
            if (!file.readText().contains(identity.intermediate)) continue
            document("res/${file.relativeTo(resources).invariantSeparatorsPath}").use(identity::rewriteXml)
        }
    }
}

val googleDistributionIdentityPatch = bytecodePatch(
    name = "Knit Google distribution identity",
    description = "Restores the stable KnitTube/KnitMusic APK identity after Morphe MicroG 8 functional patching.",
    default = false,
) {
    compatibleWith(*googleDistributionInputs.map { packageName ->
        Compatibility(packageName, if (packageName.endsWith(".music")) "KnitMusic" else "KnitTube")
    }.toTypedArray())
    dependsOn(googleIdentityResources)
    execute {
        // The official extension deliberately disables its optional Morphe
        // token route for custom package names, and retains its own ordinary
        // stream fallback. Do not patch, spoof or bypass this authorization.
        val extension = getAllClassesWithStrings().singleOrNull {
            it.type == "Lapp/morphe/extension/shared/spoof/MicroGStreamSpoofingPatch;"
        } ?: error("Morphe MicroG stream fallback contract is missing")
        val references = extension.methods.singleOrNull {
            it.name == "isMicroGSpoofingSupported" && it.returnType == "Z" && it.parameterTypes.isEmpty()
        }?.implementation?.instructions?.mapNotNull { (it as? ReferenceInstruction)?.reference }.orEmpty()
        check(references.any { it is StringReference && it.string == "app.morphe." } &&
            references.any { it is MethodReference && it.definingClass == "Ljava/lang/String;" && it.name == "startsWith" }) {
            "Morphe MicroG optional-service eligibility contract changed"
        }
        val (identity, wasIntermediate) = active
        val changed = rewriteLiveStrings(identity::replacement)
        check(!wasIntermediate || changed > 0) { "Expected Morphe intermediate runtime identity was not found" }
    }
}
