package de.kwoo.shion.patches.photos

// Verified native contracts, keyed by the selected-account-state fingerprint.
// Do not infer a binding from version numbers or from similar class names.
internal val nativeBindingRows = """
    state alfy amve
    callback cchf cgjs
    handler alfv amvb
    notifyInterface cael ccmv
    accountModel caek ccmu
    observer uks uzm
    loginService caet ccnd
    flags uat upm
    binder cbyf ceha
    mutation unr vct
    manager unq vcs
    result unv vcx
    success unu vcw
    legacy toi udb
    editor toh uda
    auditFactory shx tmq
    toggle tou udn
    source tow udp
    reason upd vei
    audit uoi vdk
    logging uol vdn
    policy tpg udz
    settings uog vdh
    auditToken chvt ckic
    uiContext chxn ckjy
    stateCallback e e
    callbackOwner a a
    handlerContext d d
    handlerLoginService e e
    handlerObservers a a
    selectedAccount a a
    previousAccount d d
    pendingAccount l l
    prefsAccount b b
    prefsFolders t t
    notify d d
    notifyCallback b b
    loggedIn n n
    useManager h g
    bindService e e
    disableMutation a a
    enableMutation e e
    setFolders d d
    commitManager j i
    createUiContext c w
    createEditor i i
    disableEditor k k
    enableEditor l l
    commitEditor a a
""".trimIndent()

internal class PhotosNativeBindings(private val values: Map<String, String>) {
    operator fun get(role: String): String = values.getValue(role)
    fun type(role: String): String = "L" + get(role) + ";"
    fun encode(): String = values.entries.joinToString(";") { (role, name) -> "$role=$name" }
}

internal fun resolvePhotosNativeBindings(stateType: String): PhotosNativeBindings {
    val rows = nativeBindingRows.lineSequence().map { it.split(' ').filter(String::isNotEmpty) }.toList()
    require(rows.all { it.size == 3 } && rows.map { it[0] }.distinct().size == rows.size) {
        "Invalid Photos binding table"
    }
    val state = rows.single { it[0] == "state" }
    val column = (1..2).singleOrNull { "L" + state[it] + ";" == stateType }
        ?: error("Unsupported Photos native binding: $stateType")
    return PhotosNativeBindings(rows.associate { it[0] to it[column] })
}
