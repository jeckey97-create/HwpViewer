package com.hwpviewer

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.appcompat.app.AlertDialog
import com.facebook.react.ReactActivity
import com.facebook.react.ReactActivityDelegate
import com.facebook.react.defaults.DefaultNewArchitectureEntryPoint.fabricEnabled
import com.facebook.react.defaults.DefaultReactActivityDelegate

class MainActivity : ReactActivity() {

  override fun onCreate(savedInstanceState: Bundle?) {
    setIntent(normalizeSharedFileIntent(intent))
    super.onCreate(savedInstanceState)
  }

  private var askedThisRun = false

  /**
   * 2026-12-26: .bin 이름 고치기(BinRenamer). 허락이 없으면 한 번 물어보고 설정 화면으로 보낸다.
   * 허락이 있으면 깨우기를 걸고 한 번 돈다.
   */
  override fun onResume() {
    super.onResume()
    if (BinRenamer.hasPermission()) { BinRenamer.start(this); return }
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R || askedThisRun) return
    askedThisRun = true
    AlertDialog.Builder(this)
      .setTitle(".bin 이름 자동으로 고치기")
      .setMessage("폰이 한글 파일(.hwpx)을 .bin 으로 저장하면 이 앱이 이름을 .hwpx 로 바꿔 둘게요.\n\n" +
        "다음 화면에서 「모든 파일 접근 허용」을 켜 주세요. 켠 뒤에 새로 받는 파일만 바꾸고, 전에 받아 둔 .bin 은 그대로 둬요.")
      .setPositiveButton("켜러 가기") { _, _ ->
        runCatching {
          startActivity(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName")))
        }.onFailure { startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION)) }
      }
      .setNegativeButton("나중에", null)
      .show()
  }

  override fun onNewIntent(intent: Intent) {
    val normalizedIntent = normalizeSharedFileIntent(intent)
    super.onNewIntent(normalizedIntent)
    setIntent(normalizedIntent)
  }

  /**
   * Returns the name of the main component registered from JavaScript. This is used to schedule
   * rendering of the component.
   */
  override fun getMainComponentName(): String = "HwpViewer"

  /**
   * Returns the instance of the [ReactActivityDelegate]. We use [DefaultReactActivityDelegate]
   * which allows you to enable New Architecture with a single boolean flags [fabricEnabled]
   */
  override fun createReactActivityDelegate(): ReactActivityDelegate =
      DefaultReactActivityDelegate(this, mainComponentName, fabricEnabled)

  private fun normalizeSharedFileIntent(sourceIntent: Intent?): Intent {
    if (sourceIntent == null) {
      return Intent()
    }

    val action = sourceIntent.action
    if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) {
      return sourceIntent
    }

    val streamUri = getSharedStreamUri(sourceIntent) ?: return sourceIntent
    return Intent(sourceIntent).apply {
      setAction(Intent.ACTION_VIEW)
      data = streamUri
      addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
  }

  @Suppress("DEPRECATION")
  private fun getSharedStreamUri(sourceIntent: Intent): Uri? {
    val singleStream = sourceIntent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
    if (singleStream != null) {
      return singleStream
    }

    val multipleStreams =
        sourceIntent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
    return multipleStreams?.firstOrNull()
  }
}
