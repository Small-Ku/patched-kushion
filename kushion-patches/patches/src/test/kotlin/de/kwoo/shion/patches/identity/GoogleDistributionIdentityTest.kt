package de.kwoo.shion.patches.identity

import javax.xml.parsers.DocumentBuilderFactory
import org.w3c.dom.Document
import kotlin.test.*

class GoogleDistributionIdentityTest {
    private val signer = "afb0fed5eeaebdd86f56a97742f4b6b33ef59875"
    private fun parse(xml: String, namespaceAware: Boolean = true): Document =
        DocumentBuilderFactory.newInstance().apply { isNamespaceAware = namespaceAware }
            .newDocumentBuilder().parse(xml.byteInputStream())

    private fun manifest(id: GoogleDistributionIdentity, namespaceAware: Boolean) = parse("""
        <manifest xmlns:android="http://schemas.android.com/apk/res/android" package="${id.intermediate}">
            <permission android:name="${id.intermediate}.permission.C2D_MESSAGE"/>
            <uses-permission android:name="${id.intermediate}.permission.C2D_MESSAGE"/>
            <uses-permission android:name="app.morphe.android.c2dm.permission.RECEIVE"/>
            <queries><package android:name="app.morphe.android.gms"/></queries>
            <application>
                <meta-data android:name="app.morphe.android.gms.SPOOFED_PACKAGE_NAME" android:value="${id.upstream}"/>
                <meta-data android:name="app.morphe.android.gms.SPOOFED_PACKAGE_SIGNATURE" android:value="$signer"/>
                <provider android:name="${id.upstream}.FileProvider" android:authorities="${id.intermediate}.fileprovider"/>
                <receiver android:name="com.google.android.c2dm.Receiver" android:permission="${id.intermediate}.permission.C2D_MESSAGE"/>
            </application>
        </manifest>
    """.trimIndent(), namespaceAware)

    @Test fun stableInstallIdentityDoesNotChangeMicroGServiceOrOriginalGoogleIdentity() {
        for (id in googleDistributionIdentities) for (aware in listOf(false, true)) {
            val document = manifest(id, aware)
            assertEquals(id to true, normalizeGoogleManifest(document))
            assertEquals(id.target, document.documentElement.getAttribute("package"))
            assertEquals(id.target + ".fileprovider", document.elements("provider").single().android("authorities"))
            assertEquals(id.upstream + ".FileProvider", document.elements("provider").single().android("name"))
            assertEquals(id.target + ".permission.C2D_MESSAGE", document.elements("permission").single().android("name"))
            assertEquals(id.target + ".permission.C2D_MESSAGE", document.elements("receiver").single().android("permission"))
            assertEquals("app.morphe.android.c2dm.permission.RECEIVE", document.elements("uses-permission")[1].android("name"))
            assertEquals("app.morphe.android.gms", document.elements("package").single().android("name"))
            assertEquals(id.upstream, document.elements("meta-data")[0].android("value"))
            assertEquals(signer, document.elements("meta-data")[1].android("value"))
            assertEquals(id to false, normalizeGoogleManifest(document))

            val settings = parse("""
                <PreferenceScreen xmlns:android="http://schemas.android.com/apk/res/android">
                  <Preference><intent android:targetPackage="${id.intermediate}" android:targetClass="com.google.android.gms.common.api.GoogleApiActivity"/></Preference>
                  <Preference><intent android:targetPackage="app.morphe.android.gms"/></Preference>
                  <string>${id.intermediate}.SuggestionProvider</string>
                </PreferenceScreen>
            """.trimIndent(), aware)
            id.rewriteXml(settings)
            assertEquals(id.target, settings.elements("intent")[0].android("targetPackage"))
            assertEquals("app.morphe.android.gms", settings.elements("intent")[1].android("targetPackage"))
            assertEquals(id.target + ".SuggestionProvider", settings.elements("string").single().textContent)
            assertEquals("content://${id.target}.fileprovider/path", id.replacement("content://${id.intermediate}.fileprovider/path"))
            assertEquals(id.target, id.replacement(id.intermediate))
            assertNull(id.replacement("app.morphe."))
            assertNull(id.replacement("app.morphe.android.gms"))
            assertNull(id.replacement("app.morphe.microg.api.potokens.service.START"))
            assertNull(id.replacement(id.upstream))
            assertNull(id.replacement(id.intermediate + "2"))
            assertNull(id.replacement("other." + id.intermediate))
        }
    }

    @Test fun rejectsMissingOrWrongMicroG8ContractAndUnknownClassNamespace() {
        val id = googleDistributionIdentities.last()
        val wrongService = manifest(id, true)
        wrongService.elements("package").single().setAndroid("name", "app.revanced.android.gms")
        assertFails { normalizeGoogleManifest(wrongService) }
        val wrongOriginal = manifest(id, true)
        wrongOriginal.elements("meta-data")[0].setAndroid("value", id.target)
        assertFails { normalizeGoogleManifest(wrongOriginal) }
        val wrongClass = manifest(id, true)
        wrongClass.elements("provider").single().setAndroid("name", id.intermediate + ".FileProvider")
        assertFails { normalizeGoogleManifest(wrongClass) }
        val wrongPackage = manifest(id, true)
        wrongPackage.documentElement.setAttribute("package", "other.app")
        assertFails { normalizeGoogleManifest(wrongPackage) }
    }
}
