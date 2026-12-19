-- argv: prompt, "1" for multiple selection, then file types (UTIs); prints one POSIX path per line
on run argv
	set thePrompt to item 1 of argv
	set multi to (item 2 of argv) is "1"
	set typeList to {}
	repeat with i from 3 to (count of argv)
		set end of typeList to (item i of argv)
	end repeat
	activate
	if (count of typeList) > 0 then
		if multi then
			set picked to choose file with prompt thePrompt of type typeList with multiple selections allowed
		else
			set picked to {choose file with prompt thePrompt of type typeList}
		end if
	else
		if multi then
			set picked to choose file with prompt thePrompt with multiple selections allowed
		else
			set picked to {choose file with prompt thePrompt}
		end if
	end if
	set out to ""
	repeat with f in picked
		set out to out & (POSIX path of f) & linefeed
	end repeat
	return out
end run
