-- Host integration regression: start with the GUI/plugin launcher's restricted PATH.
-- env PATH="$HOME/.local/bin:/usr/bin:/bin" /absolute/path/to/nvim --headless \
--   --cmd 'set eventignore=VimEnter,VimLeavePre' -u "$HOME/.config/nvim/init.lua" \
--   -l "$HOME/.config/nvim/tests/mise_path_spec.lua"
-- Session restore/save hooks are disabled to avoid modifying the user's sessions.
-- Removing mise's startup PATH fallback must make this fail.
assert(vim.fn.executable 'go' == 1, 'Go must be available without interactive shell activation')
local version = vim.system({ 'go', 'version' }, { text = true }):wait()
assert(version.code == 0, version.stderr)
assert(version.stdout:match '^go version ', version.stdout)

-- Exercise the FileType callback that previously threw ENOENT from gopls.lua.
vim.cmd 'setfiletype go'
assert(vim.bo.filetype == 'go')
print 'mise PATH and Go FileType integration tests passed'
