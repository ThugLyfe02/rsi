"""SMT model checks. Requires libz3 on Linux. Unknown is a failure."""
from ctypes import CDLL, c_void_p, c_char_p
from ctypes.util import find_library


def query(formula):
    lib = CDLL(find_library('z3') or 'libz3.so.4')
    lib.Z3_mk_config.restype = c_void_p
    lib.Z3_mk_context.argtypes = [c_void_p]
    lib.Z3_mk_context.restype = c_void_p
    lib.Z3_eval_smtlib2_string.argtypes = [c_void_p,c_char_p]
    lib.Z3_eval_smtlib2_string.restype = c_char_p
    lib.Z3_del_config.argtypes = [c_void_p]
    lib.Z3_del_context.argtypes = [c_void_p]
    config = lib.Z3_mk_config()
    ctx = lib.Z3_mk_context(config)
    try:
        return lib.Z3_eval_smtlib2_string(ctx,(formula+'\n(check-sat)').encode()).decode().strip()
    finally:
        lib.Z3_del_context(ctx)
        lib.Z3_del_config(config)


def prove(name, assumptions, claim):
    if query(assumptions) != 'sat':
        raise RuntimeError('inconsistent assumptions: '+name)
    if query(assumptions+'\n(assert (not '+claim+'))') != 'unsat':
        raise RuntimeError('unproved: '+name)
    print('proved',name)


if __name__ == '__main__':
    prove('prefix extension preserves lower bound', '''
    (declare-const best0 Int) (declare-const best1 Int)
    (declare-const other0 Int) (declare-const other1 Int)
    (declare-const w Int) (declare-const edge Int)
    (assert (and (<= best0 other0) (<= best1 other1) (>= edge 0)))
    (define-fun m ((a Int)(b Int)) Int (ite (< a b) a b))
    ''','''(and
      (<= (m best0 (+ best1 edge)) (m other0 (+ other1 edge)))
      (<= (+ w (m best1 (+ best0 edge))) (+ w (m other1 (+ other0 edge)))))''')
    prove('low support cannot pay for a flip', '''
    (declare-const rows Int) (declare-const gain Int)
    (assert (and (<= 0 rows) (< rows 30) (<= gain (* 11000 rows))))
    ''','(< (+ gain 200) 1000000)')
    prove('signed score fits i64 for every prefix', '''
    (declare-const s Int) (declare-const n Int) (declare-const k Int)
    (assert (and (<= 0 n) (<= n 100000) (<= 0 k) (<= k 16)))
    (define-fun bound () Int (+ (* 11000 n) (* k 1000100)))
    (assert (and (<= (- bound) s) (<= s bound)))
    ''','(and (< (- 9223372036854775808) s) (< s 9223372036854775807))')
    prove('no rejected route change', '''
    (declare-const p (_ BitVec 16)) (declare-const q (_ BitVec 16))
    (declare-const ok Bool) (declare-const i (_ BitVec 16))
    (assert (bvult i #x0010))
    (define-fun route ((x (_ BitVec 16))) (_ BitVec 16) (bvand #x0001 (bvlshr x i)))
    ''','(=> (not ok) (= (route p) (route (ite ok q p))))')
