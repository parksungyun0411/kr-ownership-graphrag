# kr-ownership-graphrag Kaggle T4 실행. 로컬에서 만든 입력(코드·청크·질문·그래프 A)을 비공개 데이터셋으로 받아
# LLM·임베딩 단계만 돈다. 단계 정의는 src/ownership_graph/llm_stages.py.
#   PHASE1_G0 / PHASE1_G1: GPU 0·1 에서 동시에 도는 단계, PHASE2_G0: 둘 다 끝난 뒤 GPU 0 에서 도는 단계
import subprocess

SH = r"""
set -u
W=/kaggle/working; OUT=$W/out; mkdir -p $OUT $W/logs
export HF_HOME=/tmp/hf PYTHONUNBUFFERED=1 TOKENIZERS_PARALLELISM=false VLLM_LOGGING_LEVEL=WARNING
log() { echo "$(date -u +%FT%TZ) $*" | tee -a $W/logs/steps.log; }
IN=$(dirname "$(find /kaggle/input -name requirements-gpu.txt | head -1)")
[ -f "$IN/corpus.jsonl" ] || { log "INPUT_MISSING"; find /kaggle/input -maxdepth 4 | head -50; exit 1; }
nvidia-smi --query-gpu=index,name,driver_version,memory.total --format=csv | tee $W/logs/gpu.txt
T0=$(date +%s)
uv venv -q --python 3.12 /tmp/venv && uv pip install -q --python /tmp/venv/bin/python -r $IN/requirements-gpu.txt > $W/logs/setup.log 2>&1 \
  || { log "SETUP_FAILED"; tail -30 $W/logs/setup.log; exit 1; }
uv pip freeze --python /tmp/venv/bin/python > $W/logs/freeze.txt
log "SETUP_DONE $(( $(date +%s) - T0 ))s"
PY=/tmp/venv/bin/python
export PYTHONPATH=$IN/src
run() {  # run <gpu> <tag> <단계...>
  local gpu=$1; local tag=$2; shift 2
  local t0=$(date +%s)
  log "START $tag $*"
  CUDA_VISIBLE_DEVICES=$gpu STATS_TAG=$tag $PY -m ownership_graph.llm_stages --in $IN --out $OUT "$@" > $W/logs/$tag.log 2>&1
  local rc=$?
  log "END $tag rc=$rc $(( $(date +%s) - t0 ))s"
  [ $rc -eq 0 ] || tail -40 $W/logs/$tag.log
  grep "^\[stage\]" $W/logs/$tag.log | tee -a $W/logs/steps.log
  return $rc
}
[ -n "embed extract:1/2" ] && { run 1 g1 embed extract:1/2 & }
[ -n "extract:0/2" ] && run 0 g0 extract:0/2
wait
[ -n "phrase route cypher rag" ] && run 0 g0b phrase route cypher rag
cp $W/logs/*.txt $W/logs/*.log $OUT/ 2>/dev/null
log "ALL_DONE $(( $(date +%s) - T0 ))s"
"""
# 전체 상한 2.5시간: 멈춘 단계가 Kaggle 12시간 상한까지 GPU 를 잡지 않게 한다.
# GNU timeout 은 프로세스 그룹 전체(vLLM 자식 포함)에 신호를 보내고, 아래 로그 저장은 그대로 한다.
r = subprocess.run(
    ["timeout", "-k", "60", "2.5h", "bash", "-c", SH], capture_output=True, text=True
)
if r.returncode == 124:
    open("/kaggle/working/logs/steps.log", "a").write("TIMEOUT 2.5h\n")
out = r.stdout + "\n--- stderr ---\n" + r.stderr
open("/kaggle/working/run.log", "w").write(out)
print(out[-20000:])
