package comedylocal.player

import android.text.format.DateFormat
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.BaseAdapter
import android.widget.ProgressBar
import android.widget.TextView
import java.util.Calendar
import java.util.Date

/** The programme of one channel, with a heading for every day. */
class GuideAdapter : BaseAdapter() {
    var programmes: List<Programme> = emptyList()
        private set
    private var now = 0L

    fun show(programmes: List<Programme>, now: Long) {
        this.programmes = programmes
        this.now = now
        notifyDataSetChanged()
    }

    override fun getCount() = programmes.size
    override fun getItem(position: Int) = programmes[position]
    override fun getItemId(position: Int) = position.toLong()
    override fun areAllItemsEnabled() = false
    override fun isEnabled(position: Int) = false            // a live channel: there is nothing to choose

    override fun getView(position: Int, old: View?, parent: ViewGroup): View {
        val view = old ?: LayoutInflater.from(parent.context).inflate(R.layout.programme, parent, false)
        val programme = programmes[position]
        val on = programme.isOn(now)
        fun <T : View> show(id: Int, visible: Boolean): T =
            view.findViewById<T>(id).apply { visibility = if (visible) View.VISIBLE else View.GONE }

        val newDay = position == 0 || day(programmes[position - 1].start) != day(programme.start)
        show<TextView>(R.id.day, newDay).text = heading(view, programme.start)
        view.findViewById<View>(R.id.row).apply {
            if (on) setBackgroundResource(R.color.surface) else background = null
        }
        view.findViewById<TextView>(R.id.time).text = DateFormat.getTimeFormat(view.context).format(Date(programme.start))
        view.findViewById<TextView>(R.id.title).text = programme.name
        show<TextView>(R.id.details, programme.details.isNotEmpty()).text = programme.details
        show<TextView>(R.id.on_now, on)
        show<ProgressBar>(R.id.progress, on).progress = programme.progress(now)
        return view
    }

    private fun heading(view: View, moment: Long): String = when (day(moment)) {
        day(now) -> view.context.getString(R.string.today)
        day(now, 1) -> view.context.getString(R.string.tomorrow)
        else -> DateFormat.format("EEEE, d MMMM", moment).toString()
    }

    private fun day(moment: Long, later: Int = 0): Int = Calendar.getInstance().run {
        timeInMillis = moment
        add(Calendar.DAY_OF_MONTH, later)
        get(Calendar.YEAR) * 1000 + get(Calendar.DAY_OF_YEAR)
    }
}
