# sarviewer

This repository is intended to give a simple way to measure resources usage (CPU, RAM...) in a machine. It uses sar to retrieve data and gnuplot (by default) or matplotlib to generate graphs from it.

Useful to visualize and analyze data during stress tests.

The following graphs based on sar data are generated:

* CPU usage
* Load average
* RAM usage
* I/O transfer
* Processes created per second
* Swap usage
* Context switches
* Tasks (run queue, active, blocked)
* Network interface statistics (eth0 by default)
* TCP/UDP sockets

You can generate the graphs as PNG files, or watch them live in the terminal or in a desktop window with [sarlive](#live-graphs-sarlive).

![sarlive on the desktop](screenshots/sarlive-gui.png "Live graphs with sarlive")

## Requirements

For basic functionality you will need to install **sysstat** and **gnuplot** in your system using your package manager:
```bash
# Debian & based
apt-get install sysstat gnuplot
# RHEL & based
yum install sysstat gnuplot
```

Minimum version required:

* gnuplot 4.4+
* sysstat 10.1.5+

You can check your current version with:
```bash
# Gnuplot
gnuplot --version
# Sysstat
sar -V
```

If your current distribution (for example, CentOS 6) doesn't have these versions in repositories by default, you will have to either install the needed package or build from sources.
        
If you want to generate the graphs using **matplotlib** you will need **Python 3** and the matplotlib package. The easiest way is to install it using your package manager:
```bash
# Debian & based
apt-get install python3-matplotlib
```

If your distribution doesn't provide the package, you can install it with **pip** in a virtual environment:
```bash
python3 -m venv ~/sarviewer-venv
. ~/sarviewer-venv/bin/activate
pip install matplotlib
```
The scripts use the **python3** found in your PATH, so activate the virtual environment before launching them. In a **crontab**, add its *bin* folder to the PATH instead:
```
PATH=/home/jota/sarviewer-venv/bin:/usr/local/bin:/usr/bin:/bin
```

You can check that it is available with:
```bash
python3 -c "import matplotlib; print(matplotlib.__version__)"
```

* If you are going to use the mail option (to send the graphs via email) you will need **mutt**:
```bash
# Debian & based
apt-get install mutt
# RHEL & based
yum install mutt
```

* If you want to see [live graphs](#live-graphs-sarlive) you will need **Python 3.8+**. The desktop version also needs **PyQt6** (or PySide6):
```bash
# Debian & Ubuntu
apt-get install python3-pyqt6
# Fedora
dnf install python3-pyqt6
# Arch
pacman -S python-pyqt6
```

## Usage

* Clone this repo or download it (ZIP format). Note that the files contained in data/ and graphs/ folders are only for sample purposes.
* By default the graphs are generated using gnuplot. If you want to generate them using matplotlib, change the variable **graph_generator** in the file **sarviewer.properties** from *gnuplot* to *matplotlib*
* Network interface statistics are generated for eth0 by default. Change the variable **network_interface** as needed in **sarviewer.properties** file.
* The repo can be used in two modes, depending on your needs. See below.

### Mode 1: Begin collecting data and generate graphs

* Useful for stress tests. Launch the **data_collector.sh** script if you want to begin collecting data. Specify the number of samples and interval to take each sample. Notice that whenever you want you can cancel the collector with *Ctrl+C*, interrumpting the collection of data. If it is cancelled you will need to launch the script **plotter.sh** manually. The data and graphs generated will overwrite the samples given in this repo in **data/** and **graphs/** folder respectively.

```
[jota@myserver sarviewer]$ ./data_collector.sh 
Please specify the number of samples to take-> 10
Please specify the sample interval (take sample every X seconds)-> 2
Taking 10 samples with 2 seconds interval
Total time to collect all data: 20 seconds
----------------------------------
>>> Collecting data
>>> Please wait until data collection is completed
----------------------------------
- You can abort this script with Ctrl+C, but have in mind the data will stop being collected when you cancel it.
- You will also need to manually launch script plotter.sh to generate the graphs.
```

* Once the script has finished the data collection or you have cancelled it (and subsequently launched plotter.sh) you can analyze the resource usage in the graphs (PNG format) that have been generated in the **graphs/** folder of this repo.

* You can also use parameters with the script, for example:

```
# Generate 10 samples with 1 second interval between each one
./data_collector.sh -n 10 -i 1

# Generate 10 samples with 1 second interval between each one and send results to mail
./data_collector.sh -n 10 -i 1 -m example@example.com
```

### Mode 2: Read data from sar daemon and generate graphs

* If you just want to read the data already generated by sar daemon in your system, use the script **system_data_reader.sh** and choose the sa* file you want to parse to generate the corresponding graphs. Remember that sar daemon should have been previously enabled in **/etc/default/sysstat**

```
[jota@myserver sarviewer]$ ./system_data_reader.sh 
List of sa* files available at this moment to retrieve data from:

-------------------------------------------
File sa15 with data from Linux 3.16.0-4-amd64 (myserver) 	04/15/17 	_x86_64_	(8 CPU)
File sa16 with data from Linux 3.16.0-4-amd64 (myserver) 	04/16/17 	_x86_64_	(8 CPU)
File sa17 with data from Linux 3.16.0-4-amd64 (myserver) 	04/17/17 	_x86_64_	(8 CPU)
File sa18 with data from Linux 3.16.0-4-amd64 (myserver) 	04/18/17 	_x86_64_	(8 CPU)
File sa19 with data from Linux 3.16.0-4-amd64 (myserver) 	04/19/17 	_x86_64_	(8 CPU)
File sa20 with data from Linux 3.16.0-4-amd64 (myserver) 	04/20/17 	_x86_64_	(8 CPU)
File sa21 with data from Linux 3.16.0-4-amd64 (myserver) 	04/21/17 	_x86_64_	(8 CPU)
File sa22 with data from Linux 3.16.0-4-amd64 (myserver) 	04/22/17 	_x86_64_	(8 CPU)
File sa23 with data from Linux 3.16.0-4-amd64 (myserver) 	04/23/17 	_x86_64_	(8 CPU)
-------------------------------------------

Note that the number that follows the "sa" file specifies the day of the data collected by sar daemon
Please select a sa* file from the listed above: sa15
```

* You can also use parameters with the script **system_data_reader.sh**, specifying the sa file to parse, start/ending time and an optional email address where you will receive your graphs attached. Examples:

```
# Send by email day 04 statistics
./system_data_reader.sh -f sa04 -m example@example.com

# Send by email day 04 statistics between 09:00 and 12:00
./system_data_reader.sh -f sa04 -s 09:00 -e 12:00 -m example@example.com

# Send by email day 05 statistics just since 10:00 
./system_data_reader.sh -f sa05 -s 10:00 -m example@example.com

# Just parse day 05 statistics
./system_data_reader.sh -f sa05
```

* Parameters are also useful if you want to send statistics periodically with a **crontab**. Examples: 

```
# Send graphs statistics from present day everyday at 23:30
30 23 * * * /home/jota/scripts/sarviewer/system_data_reader.sh -f sa$(date +\%d) -m example@example.com

# Send graphs statistics from the day before everyday at 23:30
30 23 * * * /home/jota/scripts/sarviewer/system_data_reader.sh -f sa$(date +\%d -d yesterday) -m example@example.com
```

## Live graphs: sarlive

**sarlive** shows the same ten graphs live, while sar is collecting the data, without generating PNG files first. There are two versions:

| Script | Where it runs | Needs |
|---|---|---|
| **sarlive.py** | In the terminal, also over SSH | Python 3.8+, sysstat |
| **sarlive_gui.py** | In a window (GNOME, KDE Plasma and other desktops) | The same, plus PyQt6 or PySide6 |

Neither of them uses gnuplot, matplotlib or the **sarviewer.properties** file. They have been tested with sysstat 12.6.

### sarlive in the terminal

![sarlive in the terminal](screenshots/sarlive.png "sarlive showing the ten graphs in the terminal")

```bash
# One sample per second
./sarlive.py

# One sample every 5 seconds
./sarlive.py -i 5

# Take 60 samples, then stop and keep the graphs on screen
./sarlive.py -n 60

# Choose the network interface (by default, the one with the default route)
./sarlive.py -I eth0
```

It can also read the data already collected by the sar daemon:

```bash
# List the saved files
./sarlive.py -l

# Show the data of day 04
./sarlive.py -f 04

# Show the data of day 04 between 09:00 and 12:00
./sarlive.py -f 04 -s 09:00 -e 12:00
```

Keys:

| Key | Action |
|---|---|
| `1`-`9`, `0` | Enlarge one graph and show its minimum, average and maximum |
| `Esc` | Back to all graphs |
| `c` | Usage of each CPU core |
| `n` | Next network interface |
| `+` / `-` | Longer / shorter time span (live data) |
| `←` / `→` | Pause and inspect earlier samples |
| `Space` | Pause or resume (sampling continues) |
| `a` | Scale CPU, memory and swap to their highest value |
| `Tab` | Next page, when the graphs do not all fit |
| `h` | Help |
| `q` | Quit |

![One graph enlarged in the terminal](screenshots/sarlive-enlarged.png "CPU graph enlarged, with minimum, average and maximum")

The terminal must support UTF-8, because the graphs are drawn with braille characters.

### sarlive on the desktop

Keep **sarlive_gui.py** and **sarlive.py** in the same folder, because the desktop version uses the terminal one to read the data.

```bash
# Open the window with live data
./sarlive_gui.py

# One sample every 5 seconds
./sarlive_gui.py -i 5

# Open the data of day 04 collected by the sar daemon
./sarlive_gui.py -f 04

# Add sarlive to the applications menu of your user, or remove it
./sarlive_gui.py --install
./sarlive_gui.py --uninstall
```

* Move the mouse over a graph to read the values of all the graphs at that moment.
* Double-click a graph to enlarge it. Press `Esc` to go back.
* Use the first button of the toolbar (**Live data**) to open a saved day or any other sar file.
* **Save image** (`Ctrl+S`) saves the visible graphs as a PNG file.
* `Space` pauses, `C` shows the usage of each CPU core, `A` scales CPU, memory and swap to their highest value, and `F11` switches to full screen.
* The colors follow the light or dark theme of the desktop.

![One graph enlarged on the desktop](screenshots/sarlive-gui-enlarged.png "CPU graph enlarged, with a dark theme")

### Notes about sarlive

* Live graphs do not need the sar daemon. Saved data does: enable it with `sudo systemctl enable --now sysstat`.
* When several samples share the same point of a graph, the highest one is shown, so short peaks stay visible.
* Live data is kept in memory only, up to 7200 samples (2 hours at one sample per second). In the terminal version you can change this limit with `--history`.
* If the title bar looks wrong on GNOME with Wayland, try `QT_QPA_PLATFORM=xcb ./sarlive_gui.py`.

## GNUPLOT samples

Some samples of graphs generated with gnuplot

* RAM

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25317096/347f1824-2872-11e7-892a-e6a5bb49558e.png "RAM usage graph")

* CPU

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25317097/3571ea86-2872-11e7-8582-44d98d0d4223.png "CPU usage graph")

* Load average 

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25317152/2775474c-2873-11e7-8253-350f9bc6276f.png "Load average")

* Processes

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25317099/3905f282-2872-11e7-96df-ed32830be482.png "Processes created per second")

## Matplotlib samples

Some samples of graphs generated with matplotlib (Python)

* RAM

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25316877/89babd1a-286e-11e7-9452-0deddc4aab49.png "RAM usage graph")

* CPU

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25316873/8269f792-286e-11e7-9277-e7fe75994b83.png "CPU usage graph")

* Load average

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25316874/86caae58-286e-11e7-9da4-5c073fab0878.png "Load average")

* Processes

![Alt text](https://cloud.githubusercontent.com/assets/12804701/25316876/884427fa-286e-11e7-813a-882947e5f3c2.png "Processes created per second")
