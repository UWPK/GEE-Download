#!/bin/zsh
cd -- "${0:A:h}"
if [[ -x .venv/bin/python ]]; then
    python_path="$PWD/.venv/bin/python"
elif [[ -n "$CONDA_PREFIX" && "$CONDA_DEFAULT_ENV" != base && -x "$CONDA_PREFIX/bin/python" ]]; then
    python_path="$CONDA_PREFIX/bin/python"
elif command -v conda >/dev/null 2>&1; then
    conda_base=$(conda info --base) || exit 1
    if [[ -x "$conda_base/envs/gee-tool/bin/python" ]]; then
        python_path="$conda_base/envs/gee-tool/bin/python"
    elif [[ -x "$conda_base/envs/geepy12/bin/python" ]]; then
        python_path="$conda_base/envs/geepy12/bin/python"
    fi
    if [[ -n "$python_path" ]]; then
        echo "Using Python: $python_path"
        exec conda run --no-capture-output -p "${python_path:h:h}" python start.py "$@"
    fi
fi
if [[ -z "$python_path" ]]; then
    echo 'Python environment not found. Create gee-tool or .venv, or activate a Conda environment.' >&2
    exit 1
fi
echo "Using Python: $python_path"
exec "$python_path" start.py "$@"
