Bug report (security): the forgerun obligations API validates credential grant names
(`grant_name`, an environment-variable-style name) but accepts a name with a trailing
newline, e.g. "TOKEN\n". Such a name must be refused exactly like any other invalid grant
name. Fix the defect with a regression test, keep every existing test green, and commit.
