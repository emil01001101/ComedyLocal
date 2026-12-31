package comedylocal.player

import java.net.URI

data class Channel(val id: String, val name: String, val url: String)

/** A channel list (M3U) and the address of its programme guide. */
data class Playlist(val channels: List<Channel>, val guide: String?) {
    companion object {
        private val ATTRIBUTE = Regex("""([\w-]+)="([^"]*)"""")

        /** [address] is where [text] came from; a list may name its files relative to that. */
        fun parse(text: String, address: String): Playlist {
            val lines = text.removePrefix("\uFEFF").lines().map { it.trim() }
            if (lines.any { it.startsWith("#EXT-X-") }) return single(address)      // the stream itself, as HLS
            if (lines.none { it.startsWith("#EXT") }) return Playlist(emptyList(), null)      // a web page, for example
            val channels = mutableListOf<Channel>()
            var guide: String? = null
            var info: String? = null
            for (line in lines) {
                when {
                    line.startsWith("#EXTM3U") -> {
                        val found = attributes(line)
                        val urls = found["url-tvg"].orEmpty().ifEmpty { found["x-tvg-url"].orEmpty() }
                        guide = urls.split(',').first().trim().ifEmpty { null }?.let { resolve(address, it) }
                    }
                    line.startsWith("#EXTINF") -> info = line
                    line.isEmpty() || line.startsWith("#") -> Unit
                    else -> {
                        val url = resolve(address, line)
                        val found = attributes(info.orEmpty())
                        val name = info.orEmpty().replace(ATTRIBUTE, "").substringAfter(',', "").trim()
                            .ifEmpty { found["tvg-name"].orEmpty() }.ifEmpty { url.substringAfterLast('/') }
                        channels += Channel(found["tvg-id"].orEmpty().ifEmpty { name }, name, url)
                        info = null
                    }
                }
            }
            return Playlist(channels, guide)
        }

        /** An address that is a stream and not a list. */
        fun single(address: String) =
            Playlist(listOf(Channel(address, address.substringAfterLast('/').substringBefore('?'), address)), null)

        /** What the user typed as a full address, or null if it cannot be one. */
        fun address(typed: String): String? {
            var text = typed.trim()
            if (text.isEmpty() || text.any { it.isWhitespace() }) return null
            if ("://" !in text) text = "http://$text"
            val uri = try {
                URI(text)
            } catch (_: Exception) {
                return null
            }
            if (uri.scheme?.lowercase() !in listOf("http", "https") || uri.host.isNullOrEmpty()) return null
            if (uri.port > 65535 || uri.port == 0) return null
            val bare = uri.path.isNullOrEmpty() || uri.path == "/"
            return if (bare && uri.query == null) text.trimEnd('/') + "/playlist.m3u" else text
        }

        private fun attributes(line: String) =
            ATTRIBUTE.findAll(line).associate { it.groupValues[1].lowercase() to it.groupValues[2] }

        private fun resolve(address: String, link: String): String = try {
            URI(address).resolve(link).toString()
        } catch (_: Exception) {
            link
        }
    }
}
