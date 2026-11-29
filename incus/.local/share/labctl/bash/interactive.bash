# Public-safe defaults for interactive development-container Bash only.
[[ $- == *i* ]] || return 0
[[ ${_LABCTL_BASH_READY:-} != 1 ]] || return 0
_LABCTL_BASH_READY=1

set -o vi
shopt -s histappend checkwinsize
HISTSIZE=10000
HISTFILESIZE=20000
HISTCONTROL=ignoreboth
HISTTIMEFORMAT='%F %T '

_labctl_bash_history() {
  local status=$?
  history -a
  history -n
  [[ ! -f ${HISTFILE:-$HOME/.bash_history} ]] || chmod 600 "${HISTFILE:-$HOME/.bash_history}"
  return "$status"
}
if [[ $(declare -p PROMPT_COMMAND 2>/dev/null) == 'declare -a '* ]]; then
  PROMPT_COMMAND+=('_labctl_bash_history')
else
  PROMPT_COMMAND="${PROMPT_COMMAND:+$PROMPT_COMMAND; }_labctl_bash_history"
fi

alias ll='ls -alF --color=auto'
alias la='ls -A --color=auto'
alias ..='cd ..'
alias ...='cd ../..'

if [[ ${TERM:-dumb} != dumb && -t 0 && -t 1 ]]; then
  # Colors are defaults only: user-provided fzf options remain authoritative.
  if [[ -z ${FZF_DEFAULT_OPTS:-} ]]; then
    export FZF_DEFAULT_OPTS='--color=bg:#1e1e2e,fg:#cdd6f4,hl:#f38ba8,bg+:#313244,fg+:#cdd6f4,hl+:#f38ba8,info:#cba6f7,prompt:#cba6f7,pointer:#f5e0dc,marker:#a6e3a1,spinner:#f5e0dc,header:#f38ba8'
  fi
  PS1='\[\e[38;2;166;227;161m\]\u@\h\[\e[0m\]:\[\e[38;2;137;180;250m\]\w\[\e[0m\]\$ '
  if ! declare -F _init_completion >/dev/null && [[ -r /usr/share/bash-completion/bash_completion ]]; then
    source /usr/share/bash-completion/bash_completion
  fi
  if [[ -r /opt/blesh/ble.sh ]]; then
    if source /opt/blesh/ble.sh --noattach; then
      bleopt default_keymap=vi
      bleopt color_scheme=catppuccin_mocha
      if command -v fzf >/dev/null; then
        ble-import -d integration/fzf-completion
        ble-import -d integration/fzf-key-bindings
      fi
      ble-attach
    fi
  fi
fi
