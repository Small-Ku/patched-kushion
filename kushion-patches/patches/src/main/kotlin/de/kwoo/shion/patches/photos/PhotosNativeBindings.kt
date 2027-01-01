package de.kwoo.shion.patches.photos

// Verified native contracts, keyed by the selected-account-state fingerprint.
// Do not infer a binding from version numbers or from similar class names.
internal val nativeBindingRows = """
    state alfy amve anqu
    callback cchf cgjs chkj
    handler alfv amvb anqr
    notifyInterface cael ccmv cdnn
    accountModel caek ccmu cdnm
    observer uks uzm vaf
    loginService caet ccnd cdnv
    flags uat upm uqd
    binder cbyf ceha cfhm
    mutation unr vct vdm
    manager unq vcs vdl
    result unv vcx vdq
    success unu vcw vdp
    legacy toi udb udr
    editor toh uda udq
    auditFactory shx tmq wwj
    toggle tou udn ued
    source tow udp uef
    reason upd vei vfa
    audit uoi vdk ved
    logging uol vdn veg
    policy tpg udz uep
    settings uog vdh vea
    auditToken chvt ckic cljk
    uiContext chxn ckjy clli
    stateCallback e e e
    callbackOwner a a a
    handlerContext d d d
    handlerLoginService e e e
    handlerObservers a a a
    selectedAccount a a a
    previousAccount d d d
    pendingAccount l l l
    prefsAccount b b b
    prefsFolders t t t
    notify d d d
    notifyCallback b b b
    loggedIn n n p
    useManager h g h
    bindService e e e
    disableMutation a a a
    enableMutation e e e
    setFolders d d d
    commitManager j i i
    createUiContext c w m
    createEditor i i i
    disableEditor k k k
    enableEditor l l l
    commitEditor a a a
""".trimIndent()

internal class PhotosNativeBindings(private val values: Map<String, String>) {
    operator fun get(role: String): String = values.getValue(role)
    fun type(role: String): String = "L" + get(role) + ";"
    fun encode(): String = values.entries.joinToString(";") { (role, name) -> "$role=$name" }
}

internal fun resolvePhotosNativeBindings(stateType: String): PhotosNativeBindings {
    val rows = nativeBindingRows.lineSequence().map { it.split(' ').filter(String::isNotEmpty) }.toList()
    require(rows.isNotEmpty() && rows.first().size >= 3 && rows.all { it.size == rows.first().size } && rows.map { it[0] }.distinct().size == rows.size) {
        "Invalid Photos binding table"
    }
    val state = rows.single { it[0] == "state" }
    val column = (1..state.lastIndex).singleOrNull { "L" + state[it] + ";" == stateType }
        ?: error("Unsupported Photos native binding: $stateType")
    return PhotosNativeBindings(rows.associate { it[0] to it[column] })
}
