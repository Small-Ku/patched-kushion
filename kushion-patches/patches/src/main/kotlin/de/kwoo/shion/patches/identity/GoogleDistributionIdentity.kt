package de.kwoo.shion.patches.identity

import org.w3c.dom.Document
import org.w3c.dom.Node

/** The intermediate name is assigned by Morphe 2.8 MicroG support.
 * It is not the identity of the MicroG service itself. */
internal data class GoogleDistributionIdentity(val target: String, val upstream: String) {
    val intermediate = "app.morphe.$target"
    private val owned = Regex("(?<![A-Za-z0-9_.])" + Regex.escape(intermediate) + "(?![A-Za-z0-9_])")
    fun replacement(value: String): String? = owned.replace(value, target).takeUnless { it == value }

    fun rewriteXml(document: Document) {
        fun rewrite(node: Node) {
            node.attributes?.let { attributes ->
                for (index in 0 until attributes.length) {
                    val attribute = attributes.item(index)
                    replacement(attribute.nodeValue)?.let { attribute.nodeValue = it }
                }
            }
            if (node.nodeType == Node.TEXT_NODE || node.nodeType == Node.CDATA_SECTION_NODE) {
                replacement(node.nodeValue)?.let { node.nodeValue = it }
            }
            val children = node.childNodes
            for (index in 0 until children.length) rewrite(children.item(index))
        }
        rewrite(document.documentElement)
    }
}

internal val googleDistributionIdentities = listOf(
    GoogleDistributionIdentity("de.kwoo.shion.youtube", "com.google.android.youtube"),
    GoogleDistributionIdentity("de.kwoo.shion.music", "com.google.android.apps.youtube.music"),
)
internal val googleDistributionInputs = googleDistributionIdentities.flatMap { listOf(it.intermediate, it.target) }
private const val MICROG = "app.morphe.android.gms"

internal fun normalizeGoogleManifest(document: Document): Pair<GoogleDistributionIdentity, Boolean> {
    val incoming = document.documentElement.getAttribute("package")
    val identity = googleDistributionIdentities.singleOrNull { incoming == it.intermediate || incoming == it.target }
        ?: error("Unexpected Google distribution input: $incoming")
    val application = document.elements("application").single()
    val metadata = document.elements("meta-data").filter { it.parentNode == application }
    fun metadataValue(key: String) = metadata.filter { it.android("name") == key }.singleOrNull()?.android("value")
    require(metadataValue("$MICROG.SPOOFED_PACKAGE_NAME") == identity.upstream) {
        "Morphe MicroG 8 original package metadata is missing or incompatible"
    }
    require(metadataValue("$MICROG.SPOOFED_PACKAGE_SIGNATURE")?.matches(Regex("[0-9a-f]{40}")) == true) {
        "Morphe MicroG 8 original signing identity is missing or malformed"
    }
    require(document.elements("package").any { it.parentNode.nodeName == "queries" && it.android("name") == MICROG }) {
        "Morphe MicroG 8 package visibility is missing"
    }

    // Clone app does not rename Java classes. Never silently rewrite a class
    // declaration if a future functional patch starts introducing such a namespace.
    for (tag in listOf("application", "activity", "activity-alias", "service", "receiver", "provider", "instrumentation")) {
        for (element in document.elements(tag)) {
            for (attribute in listOf("name", "targetActivity", "backupAgent", "appComponentFactory", "manageSpaceActivity", "parentActivityName")) {
                require(identity.replacement(element.android(attribute)) == null) {
                    "Unexpected intermediate Java component namespace: $tag/$attribute"
                }
            }
        }
    }
    identity.rewriteXml(document)
    check(document.documentElement.getAttribute("package") == identity.target)
    return identity to (incoming == identity.intermediate)
}
