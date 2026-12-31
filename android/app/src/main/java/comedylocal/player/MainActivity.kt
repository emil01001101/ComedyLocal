package comedylocal.player

import android.app.AlertDialog
import android.content.pm.ActivityInfo
import android.content.res.Configuration
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
import android.text.format.DateFormat
import android.view.OrientationEventListener
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ProgressBar
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.annotation.OptIn
import androidx.core.graphics.Insets
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.PlayerView
import java.util.Date
import java.util.concurrent.Executors

/** The only screen: the channel, its programme, and the settings as a dialog. */
@OptIn(UnstableApi::class)
class MainActivity : ComponentActivity() {
    private val main = Handler(Looper.getMainLooper())
    private val background = Executors.newFixedThreadPool(2)
    private val settings by lazy { getSharedPreferences("settings", MODE_PRIVATE) }
    private val adapter = GuideAdapter()

    private var player: LivePlayer? = null                  // only while the app is on the screen
    private var playlist: Playlist? = null
    private var channel: Channel? = null
    private var guide: Map<String, List<Programme>> = emptyMap()
    private var guideDue = 0L
    private var visit = 0                                   // answers to questions of an earlier one are ignored
    private var failures = 0
    private var waitingSince = 0L
    private var onAir: Programme? = null

    private var wide = false                                // a tablet, where both parts fit in any position
    private var chosenFullscreen = false                    // with the button; a phone on its side is always so
    private var fullscreen = false
    private var dialog: AlertDialog? = null

    private val screen by lazy { findViewById<FrameLayout>(R.id.screen) }
    private val panel by lazy { findViewById<LinearLayout>(R.id.panel) }
    private val video by lazy { findViewById<PlayerView>(R.id.player) }
    private val list by lazy { findViewById<ListView>(R.id.guide) }

    private val leaveFullscreen = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() = askFullscreen(false)
    }
    private val turned by lazy {
        // The button turns the picture; once the phone is held that way, turning it back works again.
        object : OrientationEventListener(this) {
            override fun onOrientationChanged(degrees: Int) {
                if (degrees < 0 || requestedOrientation == ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED) return
                val automatic = Settings.System.getInt(contentResolver, Settings.System.ACCELEROMETER_ROTATION, 0) == 1
                val onItsSide = degrees in 70..110 || degrees in 250..290
                val upright = degrees < 20 || degrees > 340
                if (automatic && (if (fullscreen) onItsSide else upright)) {
                    requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                }
            }
        }
    }
    private val connect = Runnable { connect() }
    private val tick = object : Runnable {
        override fun run() {
            everySecond()
            main.postDelayed(this, 1000)
        }
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        val dark = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT)
        enableEdgeToEdge(dark, dark)
        setContentView(R.layout.main)
        chosenFullscreen = state?.getBoolean("fullscreen") ?: false
        onBackPressedDispatcher.addCallback(this, leaveFullscreen)
        list.adapter = adapter
        findViewById<View>(R.id.settings).setOnClickListener { openSettings() }
        findViewById<View>(R.id.message_settings).setOnClickListener { openSettings() }
        // Also called when arrange() sets the state of the button, and then there is nothing to do.
        video.setFullscreenButtonClickListener { if (it != fullscreen) askFullscreen(it) }
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.root)) { _, insets ->
            place(insets)
            WindowInsetsCompat.CONSUMED
        }
        arrange()
        if (address().isEmpty()) openSettings()
    }

    override fun onStart() {
        super.onStart()
        player = LivePlayer(this).also {
            it.addListener(listener)
            video.player = it
        }
        failures = 0
        connect()
        main.post(tick)
        if (!wide && turned.canDetectOrientation()) turned.enable()
    }

    override fun onStop() {
        super.onStop()
        visit++
        turned.disable()
        main.removeCallbacks(tick)
        main.removeCallbacks(connect)
        video.player = null
        player?.release()                                   // the server stops working when nobody watches
        player = null
    }

    override fun onDestroy() {
        super.onDestroy()
        dialog?.dismiss()
        background.shutdownNow()
    }

    override fun onSaveInstanceState(state: Bundle) {
        super.onSaveInstanceState(state)
        state.putBoolean("fullscreen", chosenFullscreen)
    }

    override fun onConfigurationChanged(configuration: Configuration) {
        super.onConfigurationChanged(configuration)
        arrange()
    }

    // --- the channel ---

    private fun address() = settings.getString("playlist", null) ?: BuildConfig.PLAYLIST

    /** Read the list, then begin the channel. Also after every failure: the list may be another one now. */
    private fun connect() {
        main.removeCallbacks(connect)
        val address = address()
        val asked = ++visit
        if (address.isEmpty()) {
            say(getString(R.string.no_address), settings = true)
            return
        }
        if (failures == 0) say(getString(R.string.connecting))
        waitingSince = 0
        background.execute {
            val answer = runCatching { Web.playlist(address) }
            main.post {
                if (asked != visit || player == null) return@post
                val found = answer.getOrNull()
                when {
                    found == null -> failed(getString(R.string.cannot_reach, address), settings = true)
                    found.channels.isEmpty() -> failed(getString(R.string.no_channels, address), settings = true)
                    else -> opened(found)
                }
            }
        }
    }

    private fun opened(found: Playlist) {
        val same = found == playlist
        playlist = found
        val wanted = channel?.id ?: settings.getString("channel", null)
        if (!same) {
            showChannels(found.channels)
            guideDue = 0
        }
        watch(found.channels.find { it.id == wanted } ?: found.channels.first())
    }

    private fun watch(chosen: Channel) {
        channel = chosen
        settings.edit().putString("channel", chosen.id).apply()
        val group = findViewById<RadioGroup>(R.id.channels)
        group.check(playlist?.channels.orEmpty().indexOf(chosen) + 1)
        findViewById<TextView>(R.id.video_channel).text = chosen.name
        waitingSince = System.currentTimeMillis()
        player?.tune(chosen.url)
        showGuide(find = true)
    }

    private fun showChannels(channels: List<Channel>) {
        val group = findViewById<RadioGroup>(R.id.channels)
        group.clearCheck()                                  // otherwise check() takes the same number for done
        group.removeAllViews()
        channels.forEachIndexed { index, item ->
            val button = layoutInflater.inflate(R.layout.channel, group, false) as RadioButton
            button.id = index + 1
            button.text = item.name
            button.setOnClickListener {
                if (item != channel) {
                    failures = 0
                    say(getString(R.string.connecting))
                    main.removeCallbacks(connect)
                    visit++
                    watch(item)
                }
            }
            group.addView(button)
        }
        findViewById<View>(R.id.channels_row).visibility = if (channels.size > 1) View.VISIBLE else View.GONE
    }

    private val listener = object : Player.Listener {
        override fun onPlayerError(error: PlaybackException) = failed(getString(R.string.interrupted))

        override fun onPlaybackStateChanged(state: Int) {
            waitingSince = if (state == Player.STATE_BUFFERING) System.currentTimeMillis() else 0
            when (state) {
                Player.STATE_READY -> {
                    failures = 0
                    say(null)
                }
                Player.STATE_ENDED -> failed(getString(R.string.interrupted))       // a live channel has no end
            }
        }

        override fun onIsPlayingChanged(playing: Boolean) = keepAwake()
        override fun onPlayWhenReadyChanged(ready: Boolean, reason: Int) = keepAwake()
    }

    private fun failed(message: String, settings: Boolean = false) {
        say(message, settings)
        waitingSince = 0
        val wait = longArrayOf(1, 2, 4, 8)[failures.coerceAtMost(3)]
        failures++
        main.removeCallbacks(connect)
        main.postDelayed(connect, wait * 1000)
    }

    private fun keepAwake() {
        val on = WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        if (player?.playWhenReady == true) window.addFlags(on) else window.clearFlags(on)
    }

    private fun say(text: String?, settings: Boolean = false) {
        findViewById<View>(R.id.message).visibility = if (text == null) View.GONE else View.VISIBLE
        findViewById<View>(R.id.message_settings).visibility = if (settings) View.VISIBLE else View.GONE
        findViewById<TextView>(R.id.message_text).text = text
    }

    // --- the guide ---

    private fun everySecond() {
        val now = System.currentTimeMillis()
        if (waitingSince > 0 && now - waitingSince > STUCK && player?.playWhenReady == true) {
            failed(getString(R.string.interrupted))
        }
        if (now >= guideDue) readGuide(now)
        val current = programmes().find { it.isOn(now) }
        if (current != onAir) showGuide(find = true) else if (now / 1000 % 10 == 0L) showGuide(find = false)
    }

    /** Often, because the programme changes when somebody skips an episode or changes the settings. */
    private fun readGuide(now: Long) {
        val address = playlist?.guide ?: return
        guideDue = now + GUIDE_EVERY
        background.execute {
            val answer = runCatching { Web.guide(address) }
            main.post {
                if (address != playlist?.guide) return@post
                answer.onSuccess {
                    val first = guide.isEmpty()
                    guide = it
                    showGuide(find = first)
                }
            }
        }
    }

    private fun programmes() = guide[channel?.id].orEmpty()

    /** [find] brings what is on now to the top of the list. */
    private fun showGuide(find: Boolean) {
        val now = System.currentTimeMillis()
        val all = programmes()
        onAir = all.find { it.isOn(now) }
        val next = all.find { it.start > now }
        adapter.show(all, now)
        findViewById<View>(R.id.no_guide).visibility = if (all.isEmpty()) View.VISIBLE else View.GONE
        if (find) all.indexOfFirst { it.end > now }.let { if (it >= 0) list.setSelection(it) }

        findViewById<TextView>(R.id.video_now).text = onAir?.run { if (details.isEmpty()) name else "$name\n$details" }
        findViewById<TextView>(R.id.video_next).text = next?.let {
            getString(R.string.next, DateFormat.getTimeFormat(this).format(Date(it.start)), it.name)
        }
        findViewById<ProgressBar>(R.id.video_progress).apply {
            visibility = if (onAir == null) View.INVISIBLE else View.VISIBLE
            progress = onAir?.progress(now) ?: 0
        }
    }

    // --- the arrangement ---

    private fun askFullscreen(on: Boolean) {
        chosenFullscreen = on
        if (!wide) {
            requestedOrientation = if (on) ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            else ActivityInfo.SCREEN_ORIENTATION_SENSOR_PORTRAIT
        }
        arrange()
    }

    private fun arrange() {
        val now = resources.configuration
        val landscape = now.orientation == Configuration.ORIENTATION_LANDSCAPE
        wide = now.smallestScreenWidthDp >= 600
        if (!wide && requestedOrientation == ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED) chosenFullscreen = landscape
        fullscreen = chosenFullscreen || landscape && !wide
        leaveFullscreen.isEnabled = fullscreen
        video.setFullscreenButtonState(fullscreen)
        val side = landscape && wide

        findViewById<LinearLayout>(R.id.root).orientation = if (side) LinearLayout.HORIZONTAL else LinearLayout.VERTICAL
        panel.visibility = if (fullscreen) View.GONE else View.VISIBLE
        val all = LinearLayout.LayoutParams.MATCH_PARENT
        screen.layoutParams = when {
            fullscreen -> LinearLayout.LayoutParams(all, all)
            side -> LinearLayout.LayoutParams(0, all, 2f)
            else -> LinearLayout.LayoutParams(all, LinearLayout.LayoutParams.WRAP_CONTENT)
        }
        panel.layoutParams = if (side) LinearLayout.LayoutParams(0, all, 1f) else LinearLayout.LayoutParams(all, 0, 1f)
        val height = if (fullscreen || side) all else (now.screenWidthDp * resources.displayMetrics.density * 9 / 16).toInt()
        video.layoutParams = FrameLayout.LayoutParams(all, height)
        findViewById<View>(R.id.message).layoutParams = FrameLayout.LayoutParams(all, height)

        val bars = WindowCompat.getInsetsController(window, window.decorView)
        bars.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        if (fullscreen) bars.hide(WindowInsetsCompat.Type.systemBars()) else bars.show(WindowInsetsCompat.Type.systemBars())
        ViewCompat.requestApplyInsets(findViewById(R.id.root))
    }

    /** Keep clear of the bars of the system and of the camera; in fullscreen only the picture is there. */
    private fun place(insets: WindowInsetsCompat) {
        val edge = if (fullscreen) Insets.NONE
        else insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
        val side = !fullscreen && findViewById<LinearLayout>(R.id.root).orientation == LinearLayout.HORIZONTAL
        screen.setPadding(edge.left, edge.top, if (side) 0 else edge.right, if (side) edge.bottom else 0)
        panel.setPadding(if (side) 0 else edge.left, if (side) edge.top else 0, edge.right, 0)
        list.setPadding(0, 0, 0, edge.bottom)
        list.clipToPadding = false
    }

    // --- the settings ---

    private fun openSettings() {
        if (dialog?.isShowing == true) return
        val space = (24 * resources.displayMetrics.density).toInt()
        val field = EditText(this).apply {
            setText(address())
            setHint(R.string.playlist_example)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_DONE
            contentDescription = getString(R.string.playlist_address)
        }
        val help = TextView(this).apply { setText(R.string.playlist_help) }
        val version = TextView(this).apply {
            text = getString(R.string.version, BuildConfig.VERSION_NAME)
            setPadding(0, space / 2, 0, 0)
        }
        val body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(space, space / 2, space, 0)
            addView(field)
            addView(help)
            addView(version)
        }
        val builder = AlertDialog.Builder(this).setTitle(R.string.playlist_address).setView(body)
            .setPositiveButton(R.string.save, null).setNegativeButton(R.string.cancel, null)
        if (BuildConfig.PLAYLIST.isNotEmpty()) builder.setNeutralButton(R.string.use_default, null)
        val shown = builder.create()
        dialog = shown
        shown.show()

        fun save() {
            val address = Playlist.address(field.text.toString())
            if (address == null) {
                field.error = getString(R.string.playlist_wrong)
                return
            }
            shown.dismiss()
            use(address)
        }
        // Set afterwards, because these must not always close the dialog.
        shown.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener { save() }
        shown.getButton(AlertDialog.BUTTON_NEUTRAL)?.setOnClickListener { field.setText(BuildConfig.PLAYLIST) }
        field.setOnEditorActionListener { _, action, _ ->
            if (action == EditorInfo.IME_ACTION_DONE) save()
            action == EditorInfo.IME_ACTION_DONE
        }
    }

    private fun use(address: String) {
        settings.edit().putString("playlist", address).apply()
        player?.stop()
        playlist = null
        channel = null
        guide = emptyMap()
        showChannels(emptyList())
        showGuide(find = false)
        failures = 0
        connect()
    }

    private companion object {
        const val STUCK = 35_000L                           // the server itself gives up after 25 seconds
        const val GUIDE_EVERY = 120_000L
    }
}
