import json

from mednova_lab.benchmark.resources import MemoryGuard
from mednova_lab.benchmark.run import percentile, run_trials, summarise
from mednova_lab.benchmark.scoring import score
from mednova_lab.benchmark.tasks import TASKS
from mednova_lab.llm import ChatModel, GenerationResult, ModelError

BY_ID = {t.id: t for t in TASKS}


def perfect(task):
    return json.dumps({f.name: f.expected for f in task.fields})


def test_there_are_ten_unique_tasks():
    assert len(TASKS) == 10 == len(BY_ID)


def test_expected_answers_score_full_marks():
    for task in TASKS:
        graded = score(perfect(task), task)
        assert graded.strict_json and graded.schema_valid and graded.all_correct, task.id


def test_fenced_json_is_recoverable_but_not_strict():
    graded = score(f"```json\n{perfect(BY_ID['T01'])}\n```", BY_ID["T01"])
    assert not graded.strict_json and graded.recoverable_json and graded.all_correct


def test_prose_is_not_json():
    graded = score("The patient is 54.", BY_ID["T01"])
    assert not graded.recoverable_json and graded.fields_correct == 0


def test_invented_value_for_missing_field_is_wrong():
    graded = score('{"weight_kg": 82, "height_cm": 170, "hba1c_percent": null}', BY_ID["T06"])
    assert graded.field_results == {"weight_kg": True, "height_cm": False, "hba1c_percent": True}


def test_omitted_key_is_not_credited_as_null():
    graded = score('{"weight_kg": 82}', BY_ID["T06"])
    assert not graded.schema_valid and graded.fields_correct == 1


def test_wrong_types_are_wrong():
    graded = score('{"patient_name": "Alvar Testholm", "age_years": "54", "sex": "Male"}', BY_ID["T01"])
    assert not graded.schema_valid
    assert graded.field_results == {"patient_name": True, "age_years": False, "sex": True}


def test_number_is_not_accepted_as_boolean():
    graded = score('{"symptoms_present": ["fatigue", "Cough"], "chest_pain": 0, "fever": false}', BY_ID["T05"])
    assert graded.field_results == {"symptoms_present": True, "chest_pain": False, "fever": True}


def test_percentile_nearest_rank():
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile(list(range(1, 31)), 95) == 29


class BrokenModel(ChatModel):
    """Also shows that the harness depends only on the ChatModel interface."""

    def __init__(self):
        self.calls = 0

    def info(self):
        raise NotImplementedError

    def unload(self):
        pass

    def generate(self, request):
        self.calls += 1
        if self.calls == 1:
            raise ModelError("timeout")
        return GenerationResult(text="not json", model="broken", latency_s=1.0)


def test_failures_are_counted_not_dropped():
    summary = summarise(run_trials(BrokenModel(), repeats=1))
    assert summary["prompt_only"]["errors"] == 1
    assert summary["prompt_only"]["trials"] == summary["schema"]["trials"] == 10
    assert summary["schema"]["fields_correct"] == 0


def test_guard_needs_sustained_low_memory():
    guard = MemoryGuard(min_available_mb=200, sustain_s=20)
    guard.update(0, 150, 1000)
    guard.update(10, 500, 1000)  # recovery resets the timer
    guard.update(15, 150, 1000)
    guard.update(30, 150, 1000)
    assert guard.reason is None
    guard.update(35, 150, 1000)
    assert "available RAM" in guard.reason


def test_guard_stops_on_runaway_swap():
    guard = MemoryGuard(max_swap_growth_mb=1000)
    guard.update(0, 1000, 2000)
    guard.update(1, 1000, 3500)
    assert "swap" in guard.reason


def test_run_stops_early_when_asked():
    trials = run_trials(BrokenModel(), repeats=1, stop_reason=lambda: "stop")
    assert trials == []
