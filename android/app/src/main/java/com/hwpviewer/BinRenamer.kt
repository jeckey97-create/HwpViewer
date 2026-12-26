package com.hwpviewer

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.media.MediaScannerConnection
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.zip.ZipFile

/**
 * 폰이 hwpx 를 .bin 으로 저장하면 이름을 .hwpx 로 고친다 (2026-12-26 대표 「1번 자동으로 이름 고치기」).
 *
 * - 받는 앱(Claude 앱 등)이 파일 종류를 「모름(octet-stream)」 으로 넘기면 안드로이드가 이름 끝을 .bin 으로 바꿔 저장한다.
 *   받는 순간의 이름은 우리 앱이 못 바꾼다. 그래서 저장된 뒤에 고친다.
 * - 다운로드 폴더(아래 두 칸까지)의 .bin 중 속이 hwpx(zip 안에 mimetype=application/hwp+zip 또는 Contents/section0.xml)인 것만.
 * - 처음 켠 시각(기준 시각) 뒤에 생긴 파일만. 그 전에 받아 둔 .bin 은 건드리지 않는다(대표 지시).
 * - 「모든 파일 접근」 허락이 있어야 남의 앱이 저장한 파일 이름을 바꿀 수 있다(안드로이드 11 이상).
 * - 언제: ① 미디어 저장소가 바뀌면 몇 초 안에(JobScheduler 내용 변경 깨우기) ② 15분마다 ③ 앱을 열 때 ④ 폰을 켤 때 다시 걸기.
 */
object BinRenamer {
  private const val PREFS = "bin_renamer"
  private const val KEY_SINCE = "since"
  private const val JOB_CHANGE = 4101
  private const val JOB_PERIODIC = 4102

  fun hasPermission(): Boolean =
    Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && Environment.isExternalStorageManager()

  /** 앱을 열 때·폰을 켤 때 부른다. 깨우기를 걸고 한 번 돈다. */
  fun start(ctx: Context) {
    schedule(ctx)
    Thread { runCatching { scan(ctx, "시작") } }.start()
  }

  /**
   * rearm: 내용 변경 깨우기가 방금 울려서 끝난 뒤 다시 걸 때. 끝난 직후에는 getPendingJob 이 아직 옛 일을 돌려줘서
   * 「이미 걸려 있음」 으로 보고 안 걸었다(2026-12-26 에뮬레이터 시험: 첫 번째 뒤로 안 울림). 그래서 확인 없이 건다.
   */
  fun schedule(ctx: Context, rearm: Boolean = false) {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
    val js = ctx.getSystemService(JobScheduler::class.java) ?: return
    val cn = ComponentName(ctx, BinRenamerJob::class.java)
    if (rearm || js.getPendingJob(JOB_CHANGE) == null) {
      js.schedule(
        JobInfo.Builder(JOB_CHANGE, cn)
          .addTriggerContentUri(
            JobInfo.TriggerContentUri(
              MediaStore.Files.getContentUri("external"),
              JobInfo.TriggerContentUri.FLAG_NOTIFY_FOR_DESCENDANTS,
            )
          )
          .setTriggerContentUpdateDelay(1_000)
          .setTriggerContentMaxDelay(5_000)
          .build()
      )
    }
    if (js.getPendingJob(JOB_PERIODIC) == null) {
      js.schedule(
        JobInfo.Builder(JOB_PERIODIC, cn)
          .setPeriodic(15 * 60 * 1000L)
          .setPersisted(true)
          .build()
      )
    }
  }

  fun isChangeJob(id: Int) = id == JOB_CHANGE

  @Synchronized
  fun scan(ctx: Context, why: String): Int {
    if (!hasPermission()) { log(ctx, "$why: 모든 파일 접근 허락 없음 — 안 함"); return 0 }
    val prefs = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    var since = prefs.getLong(KEY_SINCE, 0L)
    if (since == 0L) {
      // 처음 허락받고 도는 때가 기준. 이 전에 받아 둔 .bin 은 그대로 둔다
      since = System.currentTimeMillis()
      prefs.edit().putLong(KEY_SINCE, since).apply()
      log(ctx, "기준 시각 정함: ${fmt(since)} — 이보다 늦게 생긴 .bin 만 바꾼다")
      return 0
    }
    val root = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
    var n = 0
    for (f in binFiles(root, 0)) {
      if (f.lastModified() < since) continue
      if (!isHwpx(f)) continue
      val dest = freeName(f.parentFile!!, f.name.dropLast(4))
      if (f.renameTo(dest)) {
        n++
        log(ctx, "$why: ${f.name} → ${dest.name}")
        MediaScannerConnection.scanFile(ctx, arrayOf(f.absolutePath, dest.absolutePath), null, null)
      } else {
        log(ctx, "$why: 이름 바꾸기 실패 ${f.absolutePath}")
      }
    }
    return n
  }

  private fun binFiles(dir: File, depth: Int): List<File> {
    val out = mutableListOf<File>()
    dir.listFiles()?.forEach { f ->
      if (f.isDirectory) { if (depth < 2 && !f.name.startsWith(".")) out += binFiles(f, depth + 1) }
      else if (f.name.endsWith(".bin", ignoreCase = true)) out += f
    }
    return out
  }

  /** hwpx 인가: zip(PK) 이고 안에 hwpx 표시가 있어야 한다. 다른 zip 은 건드리지 않는다 */
  fun isHwpx(f: File): Boolean = runCatching {
    f.inputStream().use { s -> val h = ByteArray(2); if (s.read(h) != 2 || h[0] != 'P'.code.toByte() || h[1] != 'K'.code.toByte()) return false }
    ZipFile(f).use { z ->
      val mt = z.getEntry("mimetype")?.let { e -> z.getInputStream(e).use { it.readBytes().toString(Charsets.US_ASCII).trim() } }
      mt == "application/hwp+zip" || z.getEntry("Contents/section0.xml") != null
    }
  }.getOrDefault(false)

  /** 「이름.hwpx」, 있으면 「이름 (1).hwpx」 … */
  private fun freeName(dir: File, base: String): File {
    val b = base.removeSuffix(".hwpx").removeSuffix(".HWPX")
    var f = File(dir, "$b.hwpx"); var i = 1
    while (f.exists()) { f = File(dir, "$b ($i).hwpx"); i++ }
    return f
  }

  private fun fmt(t: Long) = SimpleDateFormat("MM-dd HH:mm:ss", Locale.KOREA).format(Date(t))

  fun log(ctx: Context, line: String) {
    runCatching {
      val f = File(ctx.filesDir, "bin_renamer.txt")
      if (f.length() > 200_000) f.writeText("")
      f.appendText("[${fmt(System.currentTimeMillis())}] $line\n")
    }
  }
}

class BinRenamerJob : JobService() {
  override fun onStartJob(p: JobParameters): Boolean {
    Thread {
      val why = if (BinRenamer.isChangeJob(p.jobId)) "저장소 바뀜" else "15분마다"
      runCatching { BinRenamer.scan(this, why) }
      jobFinished(p, false)
      // 내용 변경 깨우기는 한 번 울리면 끝나서 다시 건다
      if (BinRenamer.isChangeJob(p.jobId)) BinRenamer.schedule(this, rearm = true)
    }.start()
    return true
  }

  override fun onStopJob(p: JobParameters): Boolean = false
}

/** 폰을 켜면 깨우기를 다시 건다(내용 변경 깨우기는 재부팅하면 사라진다) */
class BinRenamerBoot : BroadcastReceiver() {
  override fun onReceive(ctx: Context, i: Intent) {
    if (i.action == Intent.ACTION_BOOT_COMPLETED) BinRenamer.start(ctx)
  }
}
