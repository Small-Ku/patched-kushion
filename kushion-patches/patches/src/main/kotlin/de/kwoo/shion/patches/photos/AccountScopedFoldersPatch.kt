package de.kwoo.shion.patches.photos

import app.morphe.patcher.Fingerprint
import app.morphe.patcher.extensions.InstructionExtensions.addInstructions
import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import app.morphe.patcher.patch.bytecodePatch
import com.android.tools.smali.dexlib2.Opcode
import com.android.tools.smali.dexlib2.builder.MutableMethodImplementation
import com.android.tools.smali.dexlib2.builder.instruction.BuilderInstruction31c
import com.android.tools.smali.dexlib2.iface.instruction.ReferenceInstruction
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.TwoRegisterInstruction
import com.android.tools.smali.dexlib2.iface.reference.MethodReference
import com.android.tools.smali.dexlib2.iface.reference.StringReference
import com.android.tools.smali.dexlib2.immutable.reference.ImmutableStringReference

private const val PREF_FILE = "photos.backup.backup_prefs"
private const val BRIDGE = "Lde/kwoo/shion/extension/photos/AccountScopedFolders;"

/**
 * Identify BackupPreferencesStore by its app-private preference filename, not
 * by a ProGuard class name. The update method must perform one native
 * SharedPreferences putStringSet call, shared by the 7.99 write paths.
 */
private object BackupPrefsStoreFingerprint : Fingerprint(
    returnType = "Landroid/content/SharedPreferences;",
    parameters = emptyList(),
    strings = listOf(PREF_FILE),
)

private object SelectedAccountStateFingerprint : Fingerprint(
    returnType = "V",
    parameters = listOf("Landroid/os/Bundle;"),
    strings = listOf("current_account_id", "previous_account_id", "current_account_handler_state"),
)

/**
 * Functional patch shared by APK and root module builds. It does not alter distribution identity.
 * The existing Photos backup scheduler owns credential/account transactions.
 */
@Suppress("unused")
val accountScopedFoldersPatch = bytecodePatch(
    name = "KnitPhotos account-scoped backup folders",
    description = "Follow selected Photos account for backup, retaining device folders per account.",
    default = false,
) {
    compatibleWith(*PHOTOS_PACKAGES.toTypedArray())
    extendWith("extensions/photos-account-backup.mpe")

    execute {
        val stateType = SelectedAccountStateFingerprint.method.definingClass
        val bindings = resolvePhotosNativeBindings(stateType)
        val storeClass = classDefBy(BackupPrefsStoreFingerprint.method.definingClass)
        val store = mutableClassDefBy(storeClass)
        val candidates = store.methods.filter { method ->
            val types = method.parameterTypes.map(CharSequence::toString)
            val implementation = method.implementation ?: return@filter false
            method.returnType == "Z" &&
                types.size == 4 &&
                types[0] == types[1] &&
                types[3] == "I" &&
                implementation.instructions.count { instruction ->
                    ((instruction as? ReferenceInstruction)?.reference as? MethodReference)?.let {
                        it.definingClass == "Landroid/content/SharedPreferences\$Editor;" &&
                            it.name == "putStringSet"
                    } == true
                } == 1
        }
        require(candidates.size == 1) {
            "Unexpected Photos BackupPreferencesStore write contract: ${candidates.size} matches"
        }
        val write = candidates.single()
        val preferencesType = write.parameterTypes[1].toString()
        val prefsDef = classDefBy(preferencesType)
        require(prefsDef.fields.any { it.name == bindings["prefsAccount"] && it.type == "I" }) {
            "Backup account ID field changed"
        }
        require(prefsDef.fields.any {
            it.name == bindings["prefsFolders"] && it.type == "Lcom/google/common/collect/ImmutableSet;"
        }) { "Backup folder set field changed" }
        // The Android bridge uses reflection against this exact obfuscated
        // preference shape. Fail at patch time if even one member differs.
        val builderTypes = prefsDef.methods.filter {
            it.name == "<init>" && it.parameterTypes.size == 1 &&
                it.parameterTypes[0] != "Landroid/os/Parcel;"
        }.map { it.parameterTypes.single().toString() }.distinct()
        require(builderTypes.size == 1) { "Backup preferences builder changed: $builderTypes" }
        val builderType = builderTypes.single()
        val builder = classDefBy(builderType)
        require(builder.methods.any {
            it.name == "<init>" && it.parameterTypes.isEmpty()
        } && builder.methods.any {
            it.returnType == "V" && it.parameterTypes.map(CharSequence::toString) == listOf(preferencesType)
        } && builder.methods.any {
            it.returnType == "V" && it.parameterTypes.map(CharSequence::toString) == listOf("Ljava/util/Set;")
        } && builder.methods.any {
            it.returnType == preferencesType && it.parameterTypes.isEmpty()
        }) { "Backup preferences builder methods changed" }
        require(store.fields.count { it.type == "Landroid/content/Context;" } == 1) {
            "Backup preferences context ownership changed"
        }
        val monitorIndices = write.implementation!!.instructions.withIndex()
            .filter { it.value.opcode == Opcode.MONITOR_ENTER }.map { it.index }
        require(monitorIndices.size == 1) { "Backup store synchronization contract changed" }
        val implementation = write.implementation as MutableMethodImplementation
        // Photos 7.99 copies proposed BackupPreferences (p2) into a low-numbered
        // working register before monitor-enter. The original write uses that
        // working copy, not p2. Replacing p2 here would only update an unused
        // parameter register while persisting the previous account's buckets.
        val nativeInstructions = implementation.instructions.toList()
        val parameterStart = implementation.registerCount - write.parameterTypes.size - 1
        val proposedParameter = parameterStart + 2
        val proposedCopies = nativeInstructions.withIndex().filter { (index, instruction) ->
            index < monitorIndices.single() &&
                instruction.opcode == Opcode.MOVE_OBJECT_FROM16 &&
                (instruction as TwoRegisterInstruction).registerB == proposedParameter
        }
        require(proposedCopies.size == 1 &&
            proposedCopies.single().index == monitorIndices.single() - 1) {
            "Photos proposed preferences working-copy contract changed"
        }
        val proposedWorkingRegister =
            (proposedCopies.single().value as TwoRegisterInstruction).registerA
        require(proposedWorkingRegister < parameterStart &&
            nativeInstructions.getOrNull(monitorIndices.single() + 1)?.let {
                it.opcode == Opcode.IGET &&
                    (it as TwoRegisterInstruction).registerB == proposedWorkingRegister
            } == true) {
            "Photos backup store no longer reads its proposed working copy after the monitor"
        }

        // The original first try begins immediately after monitor-enter. Adding the
        // hook at that boundary would leave a throwing bridge outside its catchall
        // and permanently hold the store monitor. Retain the original release-and-
        // rethrow handler, and explicitly cover the injected instructions.
        val handlers = implementation.tryBlocks.flatMap { it.exceptionHandlers }
            .filter { it.exceptionType == null }.map { it.handlerCodeAddress }.distinct()
        require(handlers.size == 1) { "Unexpected Photos synchronized catchall: $handlers" }
        val monitorExitHandler = implementation.newLabelForAddress(handlers.single())
        write.addInstructions(
            monitorIndices.single() + 1,
            """
                invoke-static/range {p0 .. p2}, $BRIDGE->prepare(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;
                move-result-object v$proposedWorkingRegister
                check-cast v$proposedWorkingRegister, $preferencesType
            """.trimIndent()
        )
        val catchStart = implementation.newLabelForIndex(monitorIndices.single() + 1)
        val catchEnd = implementation.newLabelForIndex(monitorIndices.single() + 4)
        implementation.addCatch(catchStart, catchEnd, monitorExitHandler)
        // Persist the active account's folder selection from the committed
        // native preferences after every backup settings write. Previously the
        // bridge only snapshotted folders when the account ID changed.
        val storeReturnIndices = implementation.instructions.withIndex()
            .filter { it.value.opcode == Opcode.RETURN }.map { it.index }
        require(storeReturnIndices.size == 1) {
            "Backup preferences commit exit contract changed: " + storeReturnIndices
        }
        write.addInstructions(
            storeReturnIndices.single(),
            "invoke-static/range {p0 .. p0}, $BRIDGE->recordCurrent(Ljava/lang/Object;)V"
        )

        // Google Photos also adds device buckets directly through a second
        // method, bypassing BackupPreferencesStore.o(). Save that path too,
        // after its native SharedPreferences.Editor.apply().
        val directFolderWrites = store.methods.filter { method ->
            val types = method.parameterTypes.map(CharSequence::toString)
            val instructions = method.implementation?.instructions ?: return@filter false
            method.returnType == "V" &&
                types == listOf("Lcom/google/common/collect/ImmutableSet;") &&
                instructions.any { instruction ->
                    ((instruction as? ReferenceInstruction)?.reference as? MethodReference)?.let {
                        it.definingClass == "Landroid/content/SharedPreferences\$Editor;" &&
                            it.name == "putStringSet"
                    } == true
                } &&
                instructions.any { instruction ->
                    ((instruction as? ReferenceInstruction)?.reference as? MethodReference)?.let {
                        it.definingClass == "Landroid/content/SharedPreferences\$Editor;" &&
                            it.name == "apply"
                    } == true
                }
        }
        require(directFolderWrites.size == 1) {
            "Backup preferences direct-folder write contract changed: " + directFolderWrites.size
        }
        val directFolderWrite = directFolderWrites.single()
        // In the 7.99 method, p0 is held in v5 until the later asynchronous
        // k() call writes its result into v5. Hooking at RETURN_VOID would
        // therefore pass a cgdo instead of the store (and crash on Context).
        // SharedPreferences.apply() makes values visible in memory before it
        // returns, so capture the committed selection immediately afterwards.
        val directApplies = directFolderWrite.implementation!!.instructions.withIndex()
            .filter { instruction ->
                ((instruction.value as? ReferenceInstruction)?.reference as? MethodReference)?.let {
                    it.definingClass == "Landroid/content/SharedPreferences\$Editor;" &&
                        it.name == "apply"
                } == true
            }.map { it.index }
        require(directApplies.size == 1) {
            "Backup preferences direct-folder apply contract changed: " + directApplies
        }
        // Verify p0 still points to the synchronized store at the insertion
        // point. In 7.99 the method later overwrites that register with an
        // async future; this guard prevents accidentally moving the hook to
        // that later code path again.
        val directInstructions = directFolderWrite.implementation!!.instructions.toList()
        val receiverRegister = directFolderWrite.implementation!!.registerCount -
            directFolderWrite.parameterTypes.size - 1
        val directMonitors = directInstructions.withIndex()
            .filter { it.value.opcode == Opcode.MONITOR_ENTER }
        require(directMonitors.size == 1 &&
            (directMonitors.single().value as OneRegisterInstruction).registerA == receiverRegister &&
            directMonitors.single().index < directApplies.single()) {
            "Backup preferences direct write is no longer synchronized on its receiver"
        }
        require(directInstructions.withIndex().none { (index, instruction) ->
            index > directMonitors.single().index && index <= directApplies.single() &&
                instruction.opcode == Opcode.MOVE_RESULT_OBJECT &&
                (instruction as OneRegisterInstruction).registerA == receiverRegister
        }) {
            "Backup preferences receiver register overwritten before folder snapshot"
        }
        directFolderWrite.addInstructions(
            directApplies.single() + 1,
            "invoke-static/range {p0 .. p0}, $BRIDGE->recordCurrent(Ljava/lang/Object;)V"
        )
        // The viewed login account and the backup account use separate state.
        // Follow the Photos account-change notification using the native
        // BackupSettingsManager / BackupSettingsEditor implementation.
        val selectionState = mutableClassDefBy(stateType)
        fun hasField(owner: String, name: String, type: String): Boolean =
            classDefBy(owner).fields.any { it.name == name && it.type == type }
        fun hasMethod(owner: String, name: String, parameters: List<String>, returnType: String,
                      static: Boolean = false): Boolean =
            classDefBy(owner).methods.any { method ->
                method.name == name && method.returnType == returnType &&
                    method.parameterTypes.map(CharSequence::toString) == parameters &&
                    (method.accessFlags and 8 != 0) == static && method.accessFlags and 1 != 0
            }
        fun type(role: String) = bindings.type(role)
        fun field(owner: String, role: String, valueType: String) =
            hasField(type(owner), bindings[role], valueType)
        fun method(owner: String, role: String, parameters: List<String>, result: String,
                   static: Boolean = false) =
            hasMethod(type(owner), bindings[role], parameters, result, static)
        fun constructor(owner: String, parameters: List<String>) =
            hasMethod(type(owner), "<init>", parameters, "V")

        require(field("state", "selectedAccount", "I") &&
            field("state", "previousAccount", "I") &&
            field("state", "stateCallback", type("callback")) &&
            field("callback", "callbackOwner", "Ljava/lang/Object;") &&
            field("handler", "handlerContext", "Landroid/content/Context;") &&
            field("handler", "handlerObservers", "Ljava/util/List;") &&
            field("handler", "handlerLoginService", type("loginService")) &&
            field("observer", "pendingAccount", "Ljava/lang/String;") &&
            type("notifyInterface") in classDefBy(type("observer")).interfaces) {
            "Photos selected account state changed"
        }
        val notifyChange = selectionState.methods.singleOrNull { method ->
            method.name == bindings["notify"] && method.parameterTypes.isEmpty() &&
                method.returnType == "V" &&
                method.implementation?.instructions?.any { instruction ->
                    ((instruction as? ReferenceInstruction)?.reference as? MethodReference)?.let {
                        it.definingClass == type("notifyInterface") && it.name == bindings["notifyCallback"] &&
                            it.parameterTypes.map(CharSequence::toString) ==
                            listOf("Z", type("accountModel"), type("accountModel"), "I", "I") &&
                            it.returnType == "V"
                    } == true
                } == true
        } ?: error("Photos selected account notification changed")

        require(method("loginService", "loggedIn", listOf("I"), "Z") &&
            method("flags", "useManager", emptyList(), "Z") &&
            method("binder", "bindService", listOf("Landroid/content/Context;", "Ljava/lang/Class;"),
                "Ljava/lang/Object;", static = true) &&
            constructor("reason", listOf("J", "Ljava/lang/String;", "Ljava/lang/String;")) &&
            constructor("toggle", listOf(type("source"), "Ljava/lang/String;", "I")) &&
            classDefBy(type("source")).superclass == "Ljava/lang/Enum;" &&
            constructor("mutation", emptyList()) &&
            method("mutation", "disableMutation", listOf(type("toggle")), "V") &&
            method("mutation", "enableMutation",
                listOf(type("mutation"), "I", type("toggle"), type("policy"), type("settings"), "I"),
                "V", static = true) &&
            method("mutation", "setFolders", listOf("Ljava/util/Set;"), "V") &&
            method("manager", "commitManager", listOf(type("mutation"), type("logging")), type("result")) &&
            type("result") in classDefBy(type("success")).interfaces &&
            method("auditFactory", "createUiContext", listOf("Landroid/content/Context;"),
                type("uiContext"), static = true) &&
            constructor("audit", listOf(type("uiContext"), type("auditToken"))) &&
            constructor("logging", listOf(type("reason"), "I", type("audit"))) &&
            method("legacy", "createEditor", emptyList(), type("editor")) &&
            method("editor", "disableEditor", listOf(type("toggle")), "V") &&
            method("editor", "enableEditor", listOf("I", type("toggle")), "V") &&
            method("editor", "commitEditor", listOf(type("reason")), "Z")) {
            "Photos native account backup editor contract changed"
        }
        // Embed the same checked contract in the extension before its runtime
        // reflection can run. The unbound extension has no default/fallback.
        val bindingClass = mutableClassDefBy("Lde/kwoo/shion/extension/photos/NativeBindings;")
        val bindingMethod = bindingClass.methods.single { it.name == "encodedContract" &&
            it.parameterTypes.isEmpty() && it.returnType == "Ljava/lang/String;" }
        val placeholder = bindingMethod.implementation!!.instructions.withIndex().single { (_, instruction) ->
            instruction.opcode in setOf(Opcode.CONST_STRING, Opcode.CONST_STRING_JUMBO) &&
                ((instruction as? ReferenceInstruction)?.reference as? StringReference)?.string ==
                    "__KUSHION_PHOTOS_NATIVE_BINDINGS__"
        }
        bindingMethod.replaceInstruction(placeholder.index, BuilderInstruction31c(
            Opcode.CONST_STRING_JUMBO, (placeholder.value as OneRegisterInstruction).registerA,
            ImmutableStringReference(bindings.encode()),
        ))
        val accountBridge = "Lde/kwoo/shion/extension/photos/BackupAccountFollower;"
        notifyChange.addInstructions(
            0,
            "invoke-static {p0}, $accountBridge->onSelectedAccountChanged(Ljava/lang/Object;)V"
        )
    }
}
