on run argv
	set fieldSep to character id 31
	set playlistId to item 1 of argv
	set newName to item 2 of argv
	set newDescription to item 3 of argv
	set artPath to item 4 of argv
	set expectedTracks to item 5 of argv
	set changes to {}
	if (count of argv) > 5 then set changes to items 6 thru -1 of argv
	set additions to {}
	set removals to {}
	repeat with change in changes
		set changeText to change as text
		if changeText starts with "-" then
			set end of removals to text 2 thru -1 of changeText
		else
			set end of additions to text 2 thru -1 of changeText
		end if
	end repeat
	set artData to missing value
	if artPath is not "" then set artData to read (POSIX file artPath) as JPEG picture

	tell application "Music"
		if playlistId is "" then
			set targetPlaylist to make new user playlist with properties {name:newName}
		else
			set matches to (every user playlist whose persistent ID is playlistId)
			if (count of matches) is 0 then error "That playlist is no longer in Apple Music" number 1
			set targetPlaylist to item 1 of matches
		end if

		set oldIds to my trackIds(targetPlaylist)
		set trackCount to count of oldIds
		if my joined(oldIds, fieldSep) is not expectedTracks then error "The playlist changed in Apple Music, check again" number 1

		if name of targetPlaylist is not newName then set name of targetPlaylist to newName
		set currentDescription to ""
		try
			set currentDescription to description of targetPlaylist
		end try
		if currentDescription is missing value then set currentDescription to ""
		if currentDescription is not newDescription then set description of targetPlaylist to newDescription

		set wantedIds to oldIds
		set firstAddition to 1
		if (count of additions) > 0 and trackCount > 0 then
			set probeId to item 1 of additions
			duplicate (first track of library playlist 1 whose persistent ID is probeId) to targetPlaylist
			set newCount to count of tracks of targetPlaylist
			if (persistent ID of track newCount of targetPlaylist is not probeId) or (persistent ID of track 1 of targetPlaylist is not (item 1 of oldIds)) then
				if persistent ID of track 1 of targetPlaylist is probeId then delete track 1 of targetPlaylist
				error "Set this playlist to Playlist Order, Ascending in Apple Music" number 1
			end if
			set wantedIds to wantedIds & {probeId}
			set firstAddition to 2
		end if

		if (count of additions) > 0 then
			try
				repeat with i from firstAddition to count of additions
					set addition to item i of additions
					if addition contains ":" then
						set {firstIndex, lastIndex} to my rangeOf(addition)
						duplicate (tracks firstIndex thru lastIndex of targetPlaylist) to targetPlaylist
						set wantedIds to wantedIds & (items firstIndex thru lastIndex of oldIds)
					else
						duplicate (first track of library playlist 1 whose persistent ID is addition) to targetPlaylist
						set wantedIds to wantedIds & {addition}
					end if
				end repeat
				if my trackIds(targetPlaylist) is not wantedIds then error "Apple Music didn't add the songs in order, check again" number 1
			on error errMsg number errNum
				try
					if playlistId is "" then
						delete targetPlaylist
					else
						my undoAdditions(targetPlaylist, oldIds)
					end if
				end try
				error errMsg number errNum
			end try
		end if

		repeat with removal in removals
			set {firstIndex, lastIndex} to my rangeOf(removal as text)
			delete (tracks firstIndex thru lastIndex of targetPlaylist)
		end repeat

		set artState to "noart"
		if artData is not missing value then
			try
				set data of artwork 1 of targetPlaylist to artData
				set artState to "art"
			on error errMsg
				set artState to "noart:" & errMsg
			end try
		end if
		return (persistent ID of targetPlaylist) & fieldSep & artState
	end tell
end run

on trackIds(targetPlaylist)
	tell application "Music"
		if (count of tracks of targetPlaylist) is 0 then return {}
		return persistent ID of every track of targetPlaylist
	end tell
end trackIds

on joined(values, separator)
	set AppleScript's text item delimiters to separator
	set valuesText to values as text
	set AppleScript's text item delimiters to ""
	return valuesText
end joined

on rangeOf(rangeText)
	set AppleScript's text item delimiters to ":"
	set indexes to {(text item 1 of rangeText) as integer, (text item 2 of rangeText) as integer}
	set AppleScript's text item delimiters to ""
	return indexes
end rangeOf

on undoAdditions(targetPlaylist, oldIds)
	set trackCount to count of oldIds
	tell application "Music"
		set currentIds to my trackIds(targetPlaylist)
		if (count of currentIds) ≤ trackCount then return
		if trackCount > 0 and (items 1 thru trackCount of currentIds) is not oldIds then return
		delete (tracks (trackCount + 1) thru (count of currentIds) of targetPlaylist)
	end tell
end undoAdditions
