# Keep environment exports available to non-interactive shells too.
# The process-local marker prevents .bash_profile from sourcing this twice.
if [[ ${_DOTFILES_PRIVATE_PROFILE_LOADED:-} != "$$" && -f "$HOME/.private_bash_profile" ]]; then
    source "$HOME/.private_bash_profile" && _DOTFILES_PRIVATE_PROFILE_LOADED=$$
    typeset +x _DOTFILES_PRIVATE_PROFILE_LOADED
fi
export BAT_THEME="Catppuccin Mocha"
export GLAMOUR_STYLE=dark
