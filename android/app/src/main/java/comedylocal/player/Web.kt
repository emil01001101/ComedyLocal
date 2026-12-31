package comedylocal.player

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.util.zip.GZIPInputStream

/** Reads the channel list and the guide. Everything here blocks, so not on the main thread. */
object Web {
    private const val LARGEST = 50_000_000

    fun playlist(address: String): Playlist = open(address) { connection ->
        val type = connection.contentType.orEmpty().lowercase()
        // A stream has no end, so it must not be read as a list.
        if (type.startsWith("video/") || type.startsWith("application/octet-stream") && address.endsWith(".ts")) {
            Playlist.single(address)
        } else {
            Playlist.parse(read(connection.inputStream).toString(Charsets.UTF_8), address)
        }
    }

    fun guide(address: String): Map<String, List<Programme>> = open(address) { connection ->
        var data = read(connection.inputStream)
        if (data.size > 2 && data[0] == 0x1f.toByte() && data[1] == 0x8b.toByte()) {
            data = read(GZIPInputStream(ByteArrayInputStream(data)))
        }
        Guide.parse(ByteArrayInputStream(data))
    }

    private fun <T> open(address: String, use: (HttpURLConnection) -> T): T {
        val connection = URL(address).openConnection() as? HttpURLConnection ?: throw IOException("Not HTTP")
        connection.connectTimeout = 6000
        connection.readTimeout = 10000
        connection.useCaches = false
        try {
            if (connection.responseCode != 200) throw IOException("HTTP ${connection.responseCode}")
            return use(connection)
        } finally {
            connection.disconnect()
        }
    }

    private fun read(stream: InputStream): ByteArray {
        val all = ByteArrayOutputStream()
        val part = ByteArray(65536)
        while (true) {
            val count = stream.read(part)
            if (count < 0) return all.toByteArray()
            all.write(part, 0, count)
            if (all.size() > LARGEST) throw IOException("Too long")
        }
    }
}
