-- Lua Hyprland config (read by Hyprland versions that have the Lua loader).
hl.monitor({ output = "", mode = "preferred", position = "auto", scale = 1 })
hl.config({
    misc = { disable_hyprland_logo = true, force_default_wallpaper = 0 },
    animations = { enabled = false },
})
hl.on("hyprland.start", function()
    hl.exec_cmd("waybar")
end)
