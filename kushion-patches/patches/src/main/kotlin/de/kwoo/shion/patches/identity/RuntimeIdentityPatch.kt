package de.kwoo.shion.patches.identity

import app.morphe.patcher.extensions.InstructionExtensions.replaceInstruction
import com.android.tools.smali.dexlib2.Opcode
import com.android.tools.smali.dexlib2.builder.instruction.BuilderInstruction31c
import com.android.tools.smali.dexlib2.iface.instruction.OneRegisterInstruction
import com.android.tools.smali.dexlib2.iface.instruction.ReferenceInstruction
import com.android.tools.smali.dexlib2.iface.reference.StringReference
import com.android.tools.smali.dexlib2.immutable.reference.ImmutableStringReference
import app.morphe.patcher.patch.BytecodePatchContext

internal fun BytecodePatchContext.rewriteLiveStrings(replacement: (String) -> String?): Int {
    var count = 0
    getAllClassesWithStrings().forEach { classDef ->
        val matches = classDef.methods.any { method ->
            method.implementation?.instructions?.any { instruction ->
                instruction.opcode in setOf(Opcode.CONST_STRING, Opcode.CONST_STRING_JUMBO) &&
                    ((instruction as? ReferenceInstruction)?.reference as? StringReference)?.string
                        ?.let { replacement(it) != null } == true
            } == true
        }
        if (!matches) return@forEach
        val mutableClass = mutableClassDefBy(classDef)
        for (method in mutableClass.methods) {
            val replacements = method.implementation?.instructions?.mapIndexedNotNull { index, instruction ->
                if (instruction.opcode !in setOf(Opcode.CONST_STRING, Opcode.CONST_STRING_JUMBO)) return@mapIndexedNotNull null
                val value = ((instruction as ReferenceInstruction).reference as StringReference).string
                val newValue = replacement(value) ?: return@mapIndexedNotNull null
                index to BuilderInstruction31c(
                    Opcode.CONST_STRING_JUMBO, (instruction as OneRegisterInstruction).registerA,
                    ImmutableStringReference(newValue),
                )
            }.orEmpty()
            replacements.forEach { (index, instruction) -> method.replaceInstruction(index, instruction) }
            count += replacements.size
        }
    }
    return count
}
