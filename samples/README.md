# Sample data and input formats

## Make a sample capture

```bash
.venv/bin/python tools/make_sample.py samples/demo
```

It writes two hours of an invented system with one incident between 09:50 and 10:20. Names, addresses and values are
synthetic, and git ignores the folder.

Add `ExaWatcher_demodb01_….tar.gz` to a case. It holds everything: the ExaWatcher files of one database node and three
cells, an alert log, a listener log, cell metrics, CPUManager files, flash cache CSV files and a SQL*Plus spool. The
folders next to it hold the same files unpacked, to try them one by one.

Never put real captures, logs or host names in this repository.

## What each input looks like

The toolkit looks at the content of a file, and at its name where that helps. If it gets one wrong, choose the tool
yourself on the **Files** tab.

### ExaWatcher

Give it the archive of `GetExaWatcherResults.sh`, or single files. Collect from every database node, and from the storage
cells too, because only they have Cell I/O:

```bash
/opt/oracle.ExaWatcher/GetExaWatcherResults.sh --from 12/01/2026_09:00:00 --to 12/01/2026_11:00:00
```

File names look like `2026_12_01_09_00_00_VmstatExaWatcher_demodb01.dat.xz`. Each file has a header and then samples:

```
# Starting Time:	12/01/2026 09:00:00
# Collection Module:	VmstatExaWatcher
zzz <12/01/2026 09:00:00> Count:720
procs -----------memory---------- ---swap-- -----io---- -system-- ------cpu-----
```

### Alert log and listener log

Text or `log.xml`, plain or compressed. Any length works. Set *Only from* and *Only until* under Options to read one
period of a log that covers months.

### Cell metrics

Output of `list metrichistory`, from one cell or many:

```bash
dcli -g cell_group -l root "cellcli -e list metrichistory where name like \'CD_IO_.*\' and collectionTime \> \'2026-12-01T09:00:00-03:00\'" > metrichistory.lst
```

```
democel01: CD_IO_TM_R_LG_RQ    FD_00_democel01    212 us/request    2026-12-01T09:00:00-03:00
```

### ATP CPU

`CPUManager_*.json`, or a zip with a folder per node. Node names come from the folders. Without them, files are told apart
by their values.

### Flash cache content

CSV of `scripts/extract_flashcache.sh`. Two or more runs show how the content changes.

### CSV charts

Any CSV, TSV or SQL*Plus spool with a heading. The first column that holds dates becomes the axis. For SQL*Plus, use:

```sql
set markup csv on
spool result.csv
```
