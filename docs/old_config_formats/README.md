# Old configuration file formats

Reference copies of the configuration file formats that the current release of optolink2mqtt no
longer accepts, one directory per `config_version`. Each holds the
[yamale](https://github.com/23andMe/Yamale) schema of that format and the annotated example
configuration file shipped with it.

These files are frozen: don't edit them. To convert a file to the current format, use the
[configuration upgrade tool](https://f18m.github.io/viessmann-optolink2mqtt/config-upgrade/).

| Directory | `config_version` | Used by | Copied from |
|---|---|---|---|
| [v1](v1/) | 1 (also files without `config_version`) | optolink2mqtt 1.x | commit `68f3c58` |
