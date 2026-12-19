-- argv: prompt, suggested file name; prints the chosen POSIX path (asks before overwriting)
on run argv
	activate
	set f to choose file name with prompt (item 1 of argv) default name (item 2 of argv)
	return POSIX path of f
end run
