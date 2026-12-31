package comedylocal.player

import java.io.InputStream
import java.io.StringReader
import java.text.ParseException
import java.text.SimpleDateFormat
import java.util.Locale
import java.util.TimeZone
import javax.xml.parsers.SAXParserFactory
import org.xml.sax.Attributes
import org.xml.sax.InputSource
import org.xml.sax.helpers.DefaultHandler

/** Times are in milliseconds, as in System.currentTimeMillis(). */
data class Programme(val start: Long, val end: Long, val title: String) {
    /** The server writes "Show | S01E02 | Title", all of it in the title. */
    val name get() = title.substringBefore(" | ")
    val details get() = title.substringAfter(" | ", "")

    fun isOn(now: Long) = now in start until end

    /** How much of it has passed, out of 1000. */
    fun progress(now: Long) = ((now - start) * 1000 / (end - start)).toInt().coerceIn(0, 1000)
}

/** A programme guide in the XMLTV format: channel id -> its programmes in order. */
object Guide {
    fun parse(stream: InputStream): Map<String, List<Programme>> {
        val found = HashMap<String, MutableList<Programme>>()
        val handler = object : DefaultHandler() {
            private var channel = ""
            private var start = 0L
            private var end = 0L
            private var title: String? = null
            private var text: StringBuilder? = null

            // The file names a DTD that is not there, and nothing may be fetched because a file says so.
            override fun resolveEntity(publicId: String?, systemId: String?) = InputSource(StringReader(""))

            override fun startElement(uri: String?, local: String?, name: String, attributes: Attributes) {
                when (name) {
                    "programme" -> {
                        channel = attributes.getValue("channel").orEmpty()
                        start = time(attributes.getValue("start"))
                        end = time(attributes.getValue("stop"))
                        title = null
                    }
                    "title" -> if (title == null) text = StringBuilder()
                }
            }

            override fun characters(characters: CharArray, from: Int, length: Int) {
                text?.append(characters, from, length)
            }

            override fun endElement(uri: String?, local: String?, name: String) {
                when (name) {
                    "title" -> if (text != null) {
                        title = text.toString().trim()
                        text = null
                    }
                    "programme" -> if (start in 1 until end) {
                        found.getOrPut(channel) { mutableListOf() } += Programme(start, end, title.orEmpty())
                    }
                }
            }
        }
        SAXParserFactory.newInstance().newSAXParser().parse(stream, handler)
        found.values.forEach { it.sortBy(Programme::start) }
        return found
    }

    /** "20261230161052 +0100"; without a zone it is UTC. 0 if it is not a time. */
    fun time(text: String?): Long {
        val parts = text.orEmpty().trim().split(' ', limit = 2)
        if (parts[0].length < 8) return 0
        val zone = parts.getOrElse(1) { "+0000" }
        val format = SimpleDateFormat("yyyyMMddHHmmss Z", Locale.ROOT)
        format.timeZone = TimeZone.getTimeZone("UTC")
        return try {
            format.parse("${parts[0].padEnd(14, '0')} $zone")?.time ?: 0
        } catch (_: ParseException) {
            0
        }
    }
}
