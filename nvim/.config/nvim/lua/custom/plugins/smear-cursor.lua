-- Disabled: Ghostty's cursor_smear_fade shader now runs on every platform,
-- including WSL2 now that Ghostty renders through the D3D12 driver. Running
-- smear-cursor.nvim at the same time doubles the animation.
--
-- Re-enable only if the terminal shader is unavailable: restore the previous
-- plugin spec (see git history) and switch this back to
-- `if vim.fn.has 'wsl' == 1 then ... else return {} end`.
return {}
