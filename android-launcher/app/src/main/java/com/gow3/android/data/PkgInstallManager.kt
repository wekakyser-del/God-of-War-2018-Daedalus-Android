package com.gow3.android.data

import android.Manifest
import android.app.Activity
import android.app.Dialog
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.Settings
import android.widget.Toast
import java.io.File
import java.io.FileInputStream
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import ro.cobrabm.fexdroid.RuntimeInstaller

/**
 * Direct, zero-copy PKG installation.
 *
 * Base game: select a PKG and a parent for GOW 18. Updates: select a
 * PKG and install directly into the already selected game folder after title validation.
 * orbis-pkg-util opens the original local file and creates the unpacked files
 * inside that folder. The PKG is never duplicated; there is no staging folder
 * and the output is never copied between folders.
 *
 * This native extractor currently requires a directly addressable filesystem
 * path for both the PKG and destination. A remote SAF/cloud provider cannot
 * work with its seek/mmap I/O; reject it instead of making an implicit copy.
 *
 * Legacy separately selected update folders remain usable through the launcher;
 * installing an update PKG now merges it into the selected game instead.
 */
internal class PkgInstallManager(
    private val activity: Activity,
    private val onState: (busy: Boolean, message: String?) -> Unit,
) {
    companion object {
        const val REQUEST_BASE_PKG = 1008
        const val REQUEST_UPDATE_PKG = 1009
        const val REQUEST_BASE_DIRECTORY = 1010
        const val REQUEST_UPDATE_DIRECTORY = 1011
        const val REQUEST_ALL_FILES_ACCESS = 1012
        const val REQUEST_STORAGE = 1014
        private val SUPPORTED_TITLES = setOf("CUSA07408", "CUSA07410", "CUSA07411", "CUSA07412")
    }

    private data class Selection(val pkg: Uri, val update: Boolean)
    private var selected: Selection? = null
    private var selectedDestination: Uri? = null
    private var pendingPermissionUpdate: Boolean? = null
    private val installing = AtomicBoolean(false)
    private val worker = Executors.newSingleThreadExecutor()
    private val preferences get() = activity.getSharedPreferences("gow3", Activity.MODE_PRIVATE)

    private fun localized(en: String, pt: String): String =
        if (LanguageManager.read(activity) == LanguageManager.PT) pt else en

    // Baseline used error(...) on user-facing paths, which throws and
    // closes the app (observed tapping Install update PKG with no base
    // game). Show the message instead; reporting must never crash.
    private fun showMessage(message: String) {
        runCatching { onState(false, message) }
        runCatching { Toast.makeText(activity, message, Toast.LENGTH_LONG).show() }
    }

    fun pickBasePkg() = pick(false)
    fun pickUpdatePkg() {
        try {
            pick(true)
        } catch (e: Exception) {
            selected = null
            pendingPermissionUpdate = null
            showMessage(localized("Select or install the base game before the update", "Selecione ou instale o jogo base antes do update"))
        }
    }

    private fun pick(update: Boolean) {
        if (installing.get() || selected != null || pendingPermissionUpdate != null) {
            Toast.makeText(activity, localized("Finish the current selection before installing another PKG", "Finalize a seleção anterior antes de instalar outro PKG"),
                Toast.LENGTH_SHORT).show()
            return
        }
        if (update) {
            val base = preferences.getString("game_dir", null)?.let(::File)
            if (base == null || !File(base, "eboot.bin").isFile) {
                showMessage(localized("Select or install the base game before the update", "Selecione ou instale o jogo base antes do update"))
                return
            }
        }
        // targetSdk 28 uses the legacy read/write permission dialog, including
        // on Android 11+. SAF selection alone does not authorize native path I/O.
        if (activity.applicationInfo.targetSdkVersion < 30 &&
            (activity.checkSelfPermission(Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED ||
             activity.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED)) {
            pendingPermissionUpdate = update
            activity.requestPermissions(arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE,
                Manifest.permission.WRITE_EXTERNAL_STORAGE), REQUEST_STORAGE)
            return
        }
        activity.startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }, if (update) REQUEST_UPDATE_PKG else REQUEST_BASE_PKG)
    }

    fun onPermissionResult(request: Int, grantResults: IntArray) {
        if (request != REQUEST_STORAGE) return
        val update = pendingPermissionUpdate ?: return
        pendingPermissionUpdate = null
        if (grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) {
            pick(update)
        } else {
            showMessage(localized("Storage permission was not granted. Installation has not started.", "Permissão de armazenamento não concedida. A instalação não foi iniciada."))
        }
    }

    fun onPickerResult(request: Int, result: Int, data: Intent?): Boolean {
        when (request) {
            REQUEST_BASE_PKG, REQUEST_UPDATE_PKG -> {
                if (result != Activity.RESULT_OK || data?.data == null) return true
                val update = request == REQUEST_UPDATE_PKG
                selected = Selection(data.data!!, update)
                if (update) {
                    val base = preferences.getString("game_dir", null)?.let(::File)
                    if (base == null || !File(base, "eboot.bin").isFile) {
                        clearSelection()
                        showMessage(localized("Select or install the base game before the update", "Selecione ou instale o jogo base antes do update"))
                        return true
                    }
                    // Internal URI only: updates use the selected game folder.
                    selectedDestination = Uri.fromFile(base)
                    startSelectedInstall()
                    return true
                }
                // Fixed destination parent instead of the tree picker: on
                // some devices that picker opens at an empty storage root
                // and blocks every folder, making installation impossible.
                // Documents/Games on primary storage, expressed as a tree
                // URI so localDocumentFile resolution works unchanged. The
                // game folder (GOW 18) is created inside it as before.
                runCatching {
                    File(Environment.getExternalStorageDirectory(), "Documents/Games").mkdirs()
                }
                selectedDestination = DocumentsContract.buildTreeDocumentUri(
                    "com.android.externalstorage.documents", "primary:Documents/Games")
                proceedWithDestination()
                return true
            }
            REQUEST_BASE_DIRECTORY, REQUEST_UPDATE_DIRECTORY -> {
                val choice = selected
                if (result != Activity.RESULT_OK || data?.data == null ||
                    choice == null ||
                    (request == REQUEST_UPDATE_DIRECTORY) != choice.update) {
                    selected = null
                    selectedDestination = null
                    return true
                }
                selectedDestination = data.data
                try {
                    activity.contentResolver.takePersistableUriPermission(
                        data.data!!, Intent.FLAG_GRANT_READ_URI_PERMISSION or
                            Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                } catch (_: SecurityException) {
                    // The selection may be a non-persistable provider; we still
                    // validate real write access before extracting anything.
                }
                proceedWithDestination()
                return true
            }
            REQUEST_ALL_FILES_ACCESS -> {
                if (needsAllFilesAccess()) {
                    clearSelection()
                    showMessage(localized("Storage permission denied: installation cancelled", "Permissão de armazenamento negada: instalação cancelada"))
                } else {
                    startSelectedInstall()
                }
                return true
            }
            else -> return false
        }
    }

    /** All-files-access panel (when required) before extraction, else start. */
    private fun proceedWithDestination() {
        if (needsAllFilesAccess()) {
            InstallPanel(activity, localized("File access", "Acesso aos arquivos"),
                localized("Allow access to all files to extract the PKG directly on this device.",
                    "Permita o acesso a todos os arquivos para extrair o PKG diretamente no aparelho."))
                .action(localized("Allow", "Permitir")) {
                    try {
                        activity.startActivityForResult(Intent(
                            Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                            Uri.parse("package:${activity.packageName}")),
                            REQUEST_ALL_FILES_ACCESS)
                    } catch (e: Exception) {
                        clearSelection()
                        showMessage(localized("Could not request file access: ${e.message}", "Não foi possível solicitar acesso aos arquivos: ${e.message}"))
                    }
                }
                .action(localized("Cancel", "Cancelar")) { clearSelection() }
                .apply { setOnCancelListener { clearSelection() } }
                .show()
        } else {
            startSelectedInstall()
        }
    }

    private fun needsAllFilesAccess() =
        android.os.Build.VERSION.SDK_INT >= 30 &&
            activity.applicationInfo.targetSdkVersion >= 30 && !Environment.isExternalStorageManager()

    private fun clearSelection() {
        selected = null
        selectedDestination = null
    }

    private fun startSelectedInstall() {
        val choice = selected ?: return
        val destination = selectedDestination ?: return
        if (!installing.compareAndSet(false, true)) return
        clearSelection()
        onState(true, localized("Extracting PKG directly into the selected folder…", "Extraindo PKG diretamente na pasta selecionada…"))
        val dialog = InstallPanel(activity,
            if (choice.update) localized("Installing update PKG", "Instalando atualização PKG")
            else localized("Installing game PKG", "Instalando jogo PKG"),
            localized("Checking files…", "Verificando arquivos…"), busy = true)
        dialog.show()
        worker.execute {
            val result = runCatching {
                // PKG setup is available before GameActivity has ever run.
                // Install/validate the signed runtime first, on this worker.
                RuntimeInstaller.ensure(activity, activity.filesDir) { _ ->
                    activity.runOnUiThread {
                        val preparing = localized("Preparing game runtime…", "Preparando runtime do jogo…")
                        dialog.setMessage(preparing)
                        onState(true, preparing)
                    }
                }
                activity.runOnUiThread {
                    val extracting = localized("Extracting PKG directly into the selected folder…", "Extraindo PKG diretamente na pasta selecionada…")
                    dialog.setMessage(extracting)
                    onState(true, extracting)
                }
                install(choice.pkg, destination, choice.update)
            }
            activity.runOnUiThread {
                installing.set(false)
                dialog.dismiss()
                val message = result.fold(
                    onSuccess = { it },
                    onFailure = { localized("PKG not installed: ${it.message ?: it.javaClass.simpleName}", "PKG não instalado: ${it.message ?: it.javaClass.simpleName}") },
                )
                onState(false, message)
                if (activity.isFinishing || activity.isDestroyed) return@runOnUiThread
                val panel = InstallPanel(activity,
                    if (result.isSuccess) localized("PKG installed", "PKG instalado")
                    else localized("PKG installation incomplete", "Instalação PKG não concluída"), message)
                if (result.isSuccess && !choice.update) {
                    panel.action(activity.getString(com.gow3.android.R.string.pkg_update)) { pickUpdatePkg() }
                        .action(localized("Not now", "Agora não"))
                } else panel.action("OK")
                panel.show()
            }
        }
    }

    private fun install(sourceUri: Uri, targetUri: Uri, update: Boolean): String {
        val helper = File(activity.filesDir, "gow3port/arm64/bin/orbis-pkg-util")
        val bionic = File(activity.filesDir,"gow3port/run-bionic.sh").isFile
        val loader = if (bionic) File("/system/bin/linker64") else File(activity.filesDir,
            "rootfs/usr/lib/aarch64-linux-gnu/ld-linux-aarch64.so.1")
        if (!helper.isFile || !helper.canExecute() || !loader.isFile)
            throw IOException(localized("The runtime does not contain the ARM64 PKG extractor", "O runtime não contém o extrator PKG ARM64"))

        // Resolve local primary/removable-storage document IDs. Never use
        // OpenInputStream -> temporary PKG; the extractor needs random access.
        val pkg = localDocumentFile(sourceUri, directory = false)
            ?: throw IOException(localized("The PKG must be on accessible local storage. ", "O PKG precisa estar num armazenamento local acessível. ") +
                localized("Remote or cloud files cannot be extracted directly without copying them.", "Não é possível extrair diretamente um arquivo remoto/cloud sem duplicá-lo."))
        val parent = localDocumentFile(targetUri, directory = true)
            ?: throw IOException(localized("The destination is not an accessible local folder", "Pasta de destino não é um diretório local acessível"))
        if (!pkg.isFile || !pkg.canRead())
            throw IOException(localized("Original PKG unavailable: ${pkg.path}", "PKG original indisponível: ${pkg.path}"))
        // Fixed destination parent may not exist yet if creation had to wait
        // for the all-files-access grant.
        if (!update && !parent.isDirectory) parent.mkdirs()
        if (!parent.isDirectory || !parent.canWrite())
            throw IOException(localized("No write access to the selected folder", "Sem permissão de escrita na pasta escolhida"))
        val dest = if (update || parent.name.equals("GOW 18", ignoreCase = true)) parent
                   else File(parent, "GOW 18")
        if (dest.canonicalFile != dest.absoluteFile)
            throw IOException(localized("Invalid destination", "Destino inválido"))
        val base = preferences.getString("game_dir", null)?.let(::File)
        val replacingUpdate = update && base?.canonicalFile == dest.canonicalFile
        if (update && !replacingUpdate)
            throw IOException(localized("The update destination must be the selected game folder", "O destino da atualização deve ser a pasta do jogo selecionado"))
        if (!update && base != null && (base.canonicalFile == dest.canonicalFile ||
                isNested(dest.canonicalFile, base.canonicalFile)))
            throw IOException(localized("Do not extract an update inside the base game folder", "Não extraia uma atualização dentro da pasta do jogo base"))
        val updateDir = preferences.getString("update_dir", null)?.let(::File)
        if (!update && updateDir != null && updateDir.canonicalFile == dest.canonicalFile)
            throw IOException(localized("The selected folder is registered as an update", "A pasta escolhida está registrada como atualização"))

        FileInputStream(pkg).use { stream ->
            val magic = ByteArray(4)
            if (stream.read(magic) != 4 ||
                !magic.contentEquals(byteArrayOf(0x7f, 0x43, 0x4e, 0x54)))
                throw IOException(localized("The file does not have a PS4 PKG signature", "Arquivo não possui assinatura PKG PS4"))
        }
        val metadata = execute(loader, helper, listOf("info", pkg.canonicalPath), parent)
        val title = Regex("(?im)^\\s*Title ID:\\s*(CUSA[0-9]{5})\\s*$")
            .find(metadata)?.groupValues?.get(1)?.uppercase()
            ?: throw IOException(localized("TITLE_ID missing from the PKG header", "TITLE_ID ausente no cabeçalho PKG"))
        if (title !in SUPPORTED_TITLES)
            throw IOException(localized("Unsupported game $title. Supported IDs: $SUPPORTED_TITLES",
                "Jogo $title incompatível. IDs aceitos: $SUPPORTED_TITLES"))
        if (!update && base != null && File(base, "eboot.bin").isFile &&
            ParamSfoTitle.readTitleId(File(base, "sce_sys/param.sfo")) == title)
            throw IOException(localized("Game ${title} is already installed in ${base.path}; ", "O jogo ${title} já está instalado em ${base.path}; ") +
                localized("select that game folder.", "selecione essa pasta do jogo."))
        if (update) {
            if (base == null || !File(base, "eboot.bin").isFile)
                throw IOException(localized("Select or install the base game before the update", "Selecione ou instale o jogo base antes do update"))
            val baseTitle = ParamSfoTitle.readTitleId(File(base, "sce_sys/param.sfo"))
                ?: throw IOException(localized("Base game TITLE_ID unavailable", "TITLE_ID do jogo base indisponível"))
            if (baseTitle != title)
                throw IOException(localized("Update ${title} does not match game ${baseTitle}", "Atualização ${title} não corresponde ao jogo ${baseTitle}"))
        }

        // A parent may contain other games or the original PKG.
        val created = !update && !dest.exists()
        if (created && !dest.mkdir())
            throw IOException(localized("Cannot create GOW 18", "Não foi possível criar GOW 18"))
        if (!update && (dest.canonicalFile != dest.absoluteFile || !dest.canWrite() ||
                dest.list()?.isEmpty() != true))
            throw IOException(localized("GOW 18 is occupied or inaccessible. Select the existing game or another location.",
                "GOW 18 já contém arquivos ou está inacessível. Selecione o jogo existente ou outro local."))

        // After title validation, update files replace their counterparts in
        // the selected game folder. The base files absent from the PKG remain.
        try {
            val arguments = mutableListOf("extract", pkg.canonicalPath,
                "--output", dest.canonicalPath, "--quiet")
            if (replacingUpdate) arguments.add("--force")
            execute(loader, helper, arguments, dest)
            val extractedTitle = ParamSfoTitle.readTitleId(File(dest, "sce_sys/param.sfo"))
                ?: throw IOException(localized("Incomplete extraction: invalid sce_sys/param.sfo", "Extração incompleta: sce_sys/param.sfo inválido"))
            if (extractedTitle != title || !File(dest, "eboot.bin").isFile)
                throw IOException(localized("Extracted content does not match the PKG or is incomplete", "Conteúdo extraído não corresponde ao PKG ou está incompleto"))
        } catch (failure: Exception) {
            // Never clean a selected directory or a previously installed game.
            if (created && dest.canonicalFile == dest.absoluteFile) dest.deleteRecursively()
            throw failure
        }
        val edit = preferences.edit().putString("game_dir", dest.canonicalPath)
        // A new base can also change region. Do not overlay an older separate
        // update on top of it on the next launch; keep those files untouched.
        edit.remove("update_dir")
        if (!edit.commit())
            throw IOException(localized("Content extracted, but the folder could not be selected", "Conteúdo extraído, mas não foi possível selecionar a pasta"))
        val version = ParamSfoTitle.readVersion(File(dest, "sce_sys/param.sfo"))
        val supported = if (title == "CUSA07410") "1.35 / 1.36" else "1.35"
        val note = when {
            title == "CUSA07410" && version in listOf("01.36", "1.36") -> localized(
                "1.36 installed. The executable and patch locations will be checked at launch.",
                "1.36 instalada. O executável e os endereços dos patches serão verificados ao iniciar.")
            version in listOf("01.00", "1.00") -> localized(
                "Base 1.00 installed. Install update $supported for $title before playing.",
                "Base 1.00 instalada. Instale a atualização $supported de $title antes de jogar.")
            version in listOf("01.35", "1.35") -> localized(
                "1.35 installed. Patches will be checked at launch.",
                "1.35 instalada. Os patches serão verificados ao iniciar.")
            else -> localized("Check the version. Supported update: $supported.",
                "Confira a versão. Update compatível: $supported.")
        }
        val installed = if (update)
            localized("Update ${title} installed.", "Update ${title} instalado.")
        else localized("Game ${title} installed.", "Jogo ${title} instalado.")
        return "$installed $note"
    }

    private fun isNested(dir: File, ancestor: File): Boolean {
        var current: File? = dir
        while (current != null) {
            if (current == ancestor) return true
            current = current.parentFile
        }
        return false
    }

    /**
     * SAF grants do not translate into Linux pathname permissions. We only
     * resolve actual local storage volumes, then check File.canRead/Write.
     * SAF destinations backed by cloud/virtual providers are not supported
     * by the current native pathname-only PKG extractor.
     */
    private fun localDocumentFile(uri: Uri, directory: Boolean): File? {
        return try {
            if (directory && uri.scheme == "file") {
                // Only the internally generated selected-game destination uses file://.
                val selectedGame = preferences.getString("game_dir", null)?.let(::File)?.canonicalFile
                val candidate = uri.path?.let(::File)?.canonicalFile
                return if (candidate != null && candidate == selectedGame) candidate else null
            }
            val authority = uri.authority
            val result = if (authority == "com.android.externalstorage.documents") {
                val id = if (directory) DocumentsContract.getTreeDocumentId(uri)
                    else DocumentsContract.getDocumentId(uri)
                val colon = id.indexOf(':')
                if (colon <= 0) return null
                val volume = id.substring(0, colon)
                val relative = id.substring(colon + 1)
                val root = if (volume.equals("primary", ignoreCase = true)) {
                    Environment.getExternalStorageDirectory()
                } else {
                    if (!Regex("[A-Za-z0-9_-]{4,24}").matches(volume)) return null
                    File("/storage", volume)
                }
                val output = File(root, relative).canonicalFile
                if (!isNested(output, root.canonicalFile)) return null
                output
            } else {
                // Downloads/media may return their own document providers for
                // local PKGs. Resolve the real path only when the provider
                // exposes it; never stream/copy a remote file to a temp PKG.
                if (directory) return null
                val id = runCatching { DocumentsContract.getDocumentId(uri) }.getOrNull()
                val raw = if (id?.startsWith("raw:") == true) id.removePrefix("raw:")
                    else activity.contentResolver.query(uri,
                        arrayOf(android.provider.MediaStore.MediaColumns.DATA),
                        null, null, null)?.use { cursor ->
                        if (cursor.moveToFirst() && !cursor.isNull(0))
                            cursor.getString(0) else null
                    }
                if (raw.isNullOrBlank()) {
                    // Downloads provider on newer Android exposes no DATA
                    // path. Fall back to locating the same local file by
                    // display name (and size) under primary storage; the
                    // PKG itself is never copied or streamed.
                    return findLocalByName(uri)
                }
                File(raw).canonicalFile
            }
            // Reject arbitrary providers that point at app-private paths or
            // any path outside mounted external storage volumes.
            val primary = Environment.getExternalStorageDirectory().canonicalFile
            val storage = File("/storage").canonicalFile
            if (!isNested(result, primary) && !isNested(result, storage)) return null
            result
        } catch (_: Exception) {
            null
        }
    }

    /**
     * Last-resort resolution for provider URIs with no real path (e.g. the
     * Downloads list on Android 15): match DISPLAY_NAME, and SIZE when the
     * provider reports it, against files under the usual primary-storage
     * locations. Returns a file only on an exact name+size match or a
     * unique name match; ambiguous results stay unresolved.
     */
    private fun findLocalByName(uri: Uri): File? {
        var displayName: String? = null
        var size = -1L
        runCatching {
            activity.contentResolver.query(uri, arrayOf(
                android.provider.OpenableColumns.DISPLAY_NAME,
                android.provider.OpenableColumns.SIZE), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) {
                    if (!cursor.isNull(0)) displayName = cursor.getString(0)
                    if (!cursor.isNull(1)) size = cursor.getLong(1)
                }
            }
        }
        val name = displayName?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
            ?: return null
        val primary = Environment.getExternalStorageDirectory().canonicalFile
        val roots = listOf(
            File(primary, "Download"), File(primary, "Downloads"),
            File(primary, "Documents"), primary)
        val exact = mutableListOf<File>()
        val byName = mutableListOf<File>()
        var visited = 0
        fun scan(dir: File, depth: Int) {
            if (visited > 4000) return
            val entries = runCatching { dir.listFiles() }.getOrNull() ?: return
            for (entry in entries) {
                visited++
                if (entry.isDirectory) {
                    // Never descend into app-private storage trees.
                    if (depth < 3 && entry.name != "Android") scan(entry, depth + 1)
                } else if (entry.name.equals(name, ignoreCase = true)) {
                    val canonical = runCatching { entry.canonicalFile }.getOrNull()
                        ?: continue
                    if (!isNested(canonical, primary)) continue
                    if (size > 0 && canonical.length() == size) exact.add(canonical)
                    else if (size <= 0) byName.add(canonical)
                }
            }
        }
        for (root in roots) if (root.isDirectory) scan(root, 0)
        val exactUnique = exact.distinctBy { it.path }
        if (exactUnique.isNotEmpty()) return exactUnique.first()
        val nameUnique = byName.distinctBy { it.path }
        return if (nameUnique.size == 1) nameUnique.first() else null
    }

    private fun execute(loader: File, executable: File, args: List<String>,
                        workingDir: File): String {
        val prefix = if (File(activity.filesDir,"gow3port/run-bionic.sh").isFile)
            listOf(executable.absolutePath) else listOf(loader.absolutePath, executable.absolutePath)
        val builder = ProcessBuilder(prefix + args)
            .directory(workingDir)
            .redirectErrorStream(true)
        val files = activity.filesDir
        builder.environment()["LD_LIBRARY_PATH"] =
            File(files, "gow3port/arm64/lib").path + ":" +
            File(files, "rootfs/usr/lib/aarch64-linux-gnu").path + ":" +
            File(files, "rootfs/usr/lib").path
        val process = builder.start()
        val output = StringBuilder()
        process.inputStream.bufferedReader().useLines { lines ->
            lines.forEach { line ->
                if (output.length < 24_000) output.appendLine(line)
            }
        }
        val status = process.waitFor()
        if (status != 0)
            throw IOException(localized("Extraction failed (${status}): ", "Extração falhou (${status}): ") + output.takeLast(1600))
        return output.toString()
    }
}

/** Reads the TITLE_ID directly from the PS4 PARAM.SFO key and data tables. */
internal object ParamSfoTitle {
    fun readTitleId(file: File): String? =
        readText(file, "TITLE_ID")?.uppercase()?.takeIf { Regex("CUSA[0-9]{5}").matches(it) }

    fun readVersion(file: File): String? = readText(file, "APP_VER")

    private fun readText(file: File, key: String): String? = runCatching {
        if (!file.isFile || file.length() < 20 || file.length() > 8L * 1024 * 1024)
            return null
        val bytes = file.readBytes()
        val b = java.nio.ByteBuffer.wrap(bytes).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        if (b.int != 0x46535000) return null
        b.int
        val keys = b.int
        val data = b.int
        val count = b.int
        if (keys < 20 || data < keys || data > bytes.size || count !in 1..1024)
            return null
        for (i in 0 until count) {
            val entry = 20 + i * 16
            if (entry + 16 > bytes.size) return null
            val name = keys + (b.getShort(entry).toInt() and 0xffff)
            val len = b.getInt(entry + 4)
            val offset = data + b.getInt(entry + 12)
            if (name !in keys until data || len < 0 || offset < data ||
                offset.toLong() + len > bytes.size.toLong()) continue
            val nameEnd = (name until data).firstOrNull { bytes[it] == 0.toByte() } ?: continue
            if (String(bytes, name, nameEnd - name, Charsets.UTF_8) == key) {
                return String(bytes, offset, len, Charsets.UTF_8).trimEnd('\u0000')
            }
        }
        null
    }.getOrNull()
}

/** Shared installation panel for setup, extraction and the optional update. */
internal class InstallPanel(host: Activity, heading: String, message: String, busy: Boolean = false) :
    Dialog(host) {
    private fun dp(value: Int) = (value * context.resources.displayMetrics.density + 0.5f).toInt()
    private val gold = 0xffffe4aa.toInt()
    private val ink = 0xff142129.toInt()
    private val body = LinearLayout(host)
    private val status = TextView(host)
    private var primary = true

    init {
        requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        window?.setBackgroundDrawableResource(android.R.color.transparent)
        body.orientation = LinearLayout.VERTICAL
        body.setPadding(dp(22), dp(18), dp(22), dp(18))
        body.background = GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
            intArrayOf(0xff1c3441.toInt(), 0xff0a141d.toInt())).apply {
            setStroke(dp(1), 0xffc99c5a.toInt())
        }
        body.addView(TextView(host).apply {
            text = heading
            setTypeface(Typeface.SERIF, Typeface.BOLD)
            setTextColor(gold)
            textSize = 22f
        })
        status.textSize = 15f
        status.setTextColor(0xffd5e8ef.toInt())
        status.setPadding(0, dp(12), 0, dp(10))
        status.text = message
        body.addView(status)
        if (busy) {
            setCancelable(false)
            window?.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            body.addView(android.widget.ProgressBar(host, null, android.R.attr.progressBarStyleHorizontal).apply {
                isIndeterminate = true
                indeterminateTintList = android.content.res.ColorStateList.valueOf(gold)
            })
        }
        setContentView(ScrollView(host).apply { addView(body) })
        setOnShowListener {
            window?.setLayout(minOf(dp(460), context.resources.displayMetrics.widthPixels - dp(32)),
                android.view.ViewGroup.LayoutParams.WRAP_CONTENT)
        }
    }

    fun setMessage(value: String) { status.text = value }

    fun action(label: String, click: () -> Unit = {}) = apply {
        val main = primary
        primary = false
        body.addView(android.widget.Button(context).apply {
            text = label
            isAllCaps = false
            gravity = android.view.Gravity.CENTER
            minHeight = dp(48)
            setTextColor(if (main) ink else gold)
            background = android.graphics.drawable.RippleDrawable(
                android.content.res.ColorStateList.valueOf(0x338acff0),
                GradientDrawable().apply {
                    setColor(if (main) gold else ink)
                    setStroke(dp(1), 0xffc99c5a.toInt())
                }, null)
            setOnClickListener { dismiss(); click() }
        }, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(8) })
    }
}
