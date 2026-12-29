# kr-ownership-graphrag Kaggle T4 두 장 실행. 로컬에서 만든 입력(코드·청크·질문·그래프 A)을 비공개 데이터셋으로
# 받아 질의 단계만 돈다. 단계 정의는 src/ownership_graph/llm_stages.py.
#   GPU 0: 최종 질문(questions.json, graph_a.json) → out/
#   GPU 1: 개발용 질문(dev/). 출력 스키마를 고친 뒤의 재측정 → out/dev/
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
DEV=/tmp/in_dev; mkdir -p $DEV $OUT/dev; cp $IN/corpus.jsonl $IN/dev/*.json $DEV/
run() {  # run <gpu> <tag> <입력 폴더> <출력 폴더> <단계...>
  local gpu=$1; local tag=$2; local in=$3; local out=$4; shift 4
  local t0=$(date +%s)
  log "START $tag $*"
  CUDA_VISIBLE_DEVICES=$gpu STATS_TAG=$tag $PY -m ownership_graph.llm_stages --in $in --out $out "$@" > $W/logs/$tag.log 2>&1
  local rc=$?
  log "END $tag rc=$rc $(( $(date +%s) - t0 ))s"
  [ $rc -eq 0 ] || tail -40 $W/logs/$tag.log
  grep "^\[stage\]" $W/logs/$tag.log | tee -a $W/logs/steps.log
  return $rc
}
run 1 dev $DEV $OUT/dev embed phrase route cypher rag &
run 0 final $IN $OUT embed phrase route cypher rag
wait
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
