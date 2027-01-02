- **Folders the process may not enter:** loading a package raised a `PermissionError` when a folder in
  it can be listed but not entered, or when a file is a link into a closed folder. Each such file is
  a `yaml_unreadable` finding now, as an unreadable file already was. A relative path in a working
  folder that was deleted is a missing package, and no longer a `FileNotFoundError`.
