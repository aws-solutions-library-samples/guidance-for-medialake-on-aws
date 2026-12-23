- **entities:** When a page design's relationship table column names fields that none of the
  installed linked types has, and some of the types the rows can link to are not installed on
  your account, the designer now shows a warning under that column (`ENTITYVIEW-050`) instead of
  saying nothing. The warning lists the fields and the types that could not be checked, for
  example a misspelt `startTmie` while the scene type is not installed. The design can still be
  saved and published. When every linked type is installed, such a column is still refused
  (`ENTITYVIEW-049`).
