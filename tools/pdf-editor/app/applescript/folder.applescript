-- argv: prompt; prints the chosen folder's POSIX path
on run argv
	activate
	return POSIX path of (choose folder with prompt (item 1 of argv))
end run
