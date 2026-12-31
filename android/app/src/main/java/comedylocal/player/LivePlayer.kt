package comedylocal.player

import android.content.Context
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory

/** A player for a live channel: after a pause it goes on with what is on now, and it has no speed. */
@OptIn(UnstableApi::class)
class LivePlayer(context: Context) : ForwardingPlayer(create(context)) {
    private var url: String? = null

    /** Begin [url], or begin it again, with what is on now. */
    fun tune(url: String) {
        this.url = url
        stop()                                              // a new decoder: the next channel may have another size
        setMediaItem(MediaItem.fromUri(Uri.parse(url)))
        prepare()
        super.play()
    }

    override fun play() {
        val address = url
        if (playWhenReady || address == null) super.play() else tune(address)
    }

    override fun setPlayWhenReady(playWhenReady: Boolean) = if (playWhenReady) play() else pause()

    override fun getAvailableCommands(): Player.Commands =
        super.getAvailableCommands().buildUpon().remove(COMMAND_SET_SPEED_AND_PITCH).build()

    override fun isCommandAvailable(command: Int) =
        command != COMMAND_SET_SPEED_AND_PITCH && super.isCommandAvailable(command)

    private companion object {
        fun create(context: Context): ExoPlayer {
            // An idle server needs some seconds before it sends the first picture.
            val http = DefaultHttpDataSource.Factory().setConnectTimeoutMs(8000).setReadTimeoutMs(30000)
                .setUserAgent("ComedyLocal/${BuildConfig.VERSION_NAME} (Android)")
            val buffer = DefaultLoadControl.Builder().setBufferDurationsMs(15000, 50000, 1500, 3000).build()
            val sound = AudioAttributes.Builder().setUsage(C.USAGE_MEDIA)
                .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build()
            return ExoPlayer.Builder(context, DefaultMediaSourceFactory(http)).setLoadControl(buffer)
                .setAudioAttributes(sound, true).setHandleAudioBecomingNoisy(true).build()
        }
    }
}
