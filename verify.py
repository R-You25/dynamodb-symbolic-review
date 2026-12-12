"""Symbolically execute the *same service functions* using an SMT array table.
Limited toy executor: branch replay, equality, integer addition, no arbitrary Python sandbox.
Only trusted local code. No actual network calls.
"""
import ctypes as C
import ctypes.util
import re
import time
from pathlib import Path
import service

# Small SMT expression builder; Python bool() records the branch and replays alternatives.
def term(x):
    if isinstance(x, E): return x.s
    if type(x) is bool: return str(x).lower()
    if type(x) is int: return str(x) if x >= 0 else f'(- {-x})'
    if type(x) is str: return '"' + x.replace('"','""') + '"'
    raise TypeError(type(x))
def op(name, *xs): return E('(' + name + ' ' + ' '.join(map(term,xs)) + ')')
def Not(x): return op('not',x)
def And(*xs): return op('and',*xs) if xs else E('true')
def Or(*xs): return op('or',*xs) if xs else E('false')
def If(c,a,b): return op('ite',c,a,b)
class Branch(Exception): pass
class E:
    def __init__(self,s): self.s=s
    def __eq__(self,o): return op('=',self,o)
    def __ne__(self,o): return Not(self==o)
    def __add__(self,o): return op('+',self,o)
    def __bool__(self):
        global cursor
        if cursor == len(decisions): raise Branch()
        choice=decisions[cursor]; cursor+=1
        guards.append(self if choice else Not(self))
        return choice

actor,owner,item,data,auth,fail,db=map(E,['actor','owner','item','payload','authenticated','fail','db'])
def key(o,i): return op('key',o,i)
def select(d,k): return op('select',d,k)
def exists(v): return op('(_ is row)',v)
def content(v): return op('body',v)
def row(v): return op('row',v)
ABSENT=E('absent')
def store(d,k,v): return op('store',d,k,v)

class SymbolicTable:
    def __init__(self): self.state=db
    def get_item(self, *, Key, ConsistentRead):
        if fail: raise service.Unavailable()
        if ConsistentRead is not True: raise NotImplementedError()
        v=select(self.state,key(Key['PK'],Key['SK']))
        if exists(v): return {'Item':{**Key,'data':content(v)}}
        return {}
    def put_item(self, *, Item, ConditionExpression=None):
        if fail: raise service.Unavailable()
        k=key(Item['PK'],Item['SK'])
        if ConditionExpression not in (None,'attribute_not_exists(PK)'): raise NotImplementedError()
        if ConditionExpression and exists(select(self.state,k)): raise service.ConditionalFailed()
        self.state=store(self.state,k,row(Item['data']))
        return {}
    def delete_item(self, *, Key, ConditionExpression=None):
        if fail: raise service.Unavailable()
        k=key(Key['PK'],Key['SK'])
        if ConditionExpression not in (None,'attribute_exists(PK)'): raise NotImplementedError()
        if ConditionExpression and not exists(select(self.state,k)): raise service.ConditionalFailed()
        self.state=store(self.state,k,ABSENT)
        return {}

# Independent, declarative specification. DB is arbitrary, not a few seeded records.
# Exact post-state equality includes all unrelated keys, not only the requested row.
def spec(action):
    k=key(owner,item); old=select(db,k); present=exists(old)
    allowed=And(auth,actor==owner,Not(fail))
    if action=='create':
        code=If(present,409,201); body=''; after=If(And(allowed,Not(present)),store(db,k,row(data)),db)
    elif action=='read':
        code=If(present,200,404); body=If(And(allowed,present),content(old),''); after=db
    elif action=='delete':
        code=If(present,204,404); body=''; after=If(And(allowed,present),store(db,k,ABSENT),db)
    else: raise ValueError(action)
    return If(auth,If(actor==owner,If(fail,503,code),403),401),body,after

def symbolic_violation(fn, action):
    global decisions,cursor,guards
    pending=[[]]; violations=[]; paths=0
    expected=spec(action)
    while pending:
        decisions=pending.pop(); cursor=0; guards=[]; table=SymbolicTable()
        try: status,body=fn(table,actor,owner,item,data,auth)
        except Branch:
            pending.extend([decisions+[False],decisions+[True]])
            continue
        except service.Unavailable:
            status,body=500,''  # unhandled backend error becomes server error
        paths+=1
        actual=(status,body,table.state)
        differences=[Not(op('=',a,b)) for a,b in zip(actual,expected)]
        violations.append(And(*guards,Or(*differences)))
    return Or(*violations),paths

DECL='''(declare-datatypes () ((Key (key (pk Int) (sk Int)))))
(declare-datatypes () ((Value (absent) (row (body String)))))
(declare-const db (Array Key Value))
(declare-const actor Int) (declare-const owner Int) (declare-const item Int)
(declare-const payload String) (declare-const authenticated Bool) (declare-const fail Bool)
(assert (and (> actor 0) (> owner 0) (> item 0)))
'''
# Counterexample projection: all keys accessed by our variants are in these four locations.
KEYS=['(key owner item)','(key actor item)','(key owner (+ item 1))','(key actor (+ item 1))']
VARS=['actor','owner','item','payload','authenticated','fail']
ALIASES=''
for j,k in enumerate(KEYS):
    ALIASES+=f'(define-fun p{j} () Bool ((_ is row) (select db {k})))\n(define-fun v{j} () String (ite p{j} (body (select db {k})) ""))\n'
    VARS.extend([f'p{j}',f'v{j}'])

try: import z3
except ImportError: z3=None

def native_solve(query):
    libpath=ctypes.util.find_library('z3')
    if not libpath: raise RuntimeError('Install z3-solver: pip install z3-solver')
    lib=C.CDLL(libpath)
    def bind(n,args,r):
        f=getattr(lib,n); f.argtypes=args; f.restype=r; return f
    p=C.c_void_p
    cfg=bind('Z3_mk_config',[],p)(); ctx=bind('Z3_mk_context',[p],p)(cfg)
    bind('Z3_del_config',[p],None)(cfg)
    ev=bind('Z3_eval_smtlib2_string',[p,C.c_char_p],C.c_char_p)
    try:
        status=ev(ctx,('(set-option :timeout 5000) '+query+' (check-sat)').encode()).decode().strip()
        if status not in ('sat','unsat','unknown'): raise RuntimeError(status)
        if status!='sat': return status,None
        raw=ev(ctx,('(get-value ('+' '.join(VARS)+'))').encode()).decode()
        # The model gives positive IDs, booleans and SMT string literals.
        vals={}
        for name,v in re.findall(r'\((\w+)\s+("(?:[^"]|"")*"|true|false|\d+)\)',raw):
            if v.startswith('"'):
                s=v[1:-1].replace('""','"'); vals[name]=re.sub(r'\\u\{([0-9a-fA-F]+)\}',lambda m:chr(int(m[1],16)),s)
            elif v in ('true','false'): vals[name]=v=='true'
            else: vals[name]=int(v)
        if set(vals)!=set(VARS): raise RuntimeError(raw)
        return status,vals
    finally: bind('Z3_del_context',[p],None)(ctx)

def solve(f):
    # Native fallback is used in the current Linux environment. PyPI z3-solver works on Mac.
    query=DECL+ALIASES+'(assert '+term(f)+')'
    if z3 is None: return native_solve(query)
    # Define aliases as constants with assertions so they are available to model.eval.
    extra=''
    for j,k in enumerate(KEYS):
        extra+=f'(declare-const pp{j} Bool)(assert (= pp{j} p{j}))(declare-const vv{j} String)(assert (= vv{j} v{j}))'
    solver=z3.Solver(); solver.set(timeout=5000); solver.from_string(query+extra)
    status=str(solver.check())
    if status!='sat': return status,None
    m=solver.model(); out={}
    for n in VARS:
        if n in ('actor','owner','item'): out[n]=m.eval(z3.Int(n),model_completion=True).as_long()
        elif n in ('authenticated','fail') or n.startswith('p') and n!='payload':
            out[n]=z3.is_true(m.eval(z3.Bool('p'+n if n.startswith('p') else n),model_completion=True))
        else: out[n]=m.eval(z3.String('v'+n if n.startswith('v') else n),model_completion=True).as_string()
    return status,out

# Variants are intentionally seeded bugs, not measured output from an external AI.
SOURCE=Path(__file__).with_name('service.py').read_text()
def edit_function(src,name,old,new):
    start=src.index('\ndef '+name+'('); end=src.find('\ndef ',start+1)
    if end==-1: end=len(src)
    segment=src[start:end]; assert segment.count(old)==1,(name,old)
    return src[:start]+segment.replace(old,new)+src[end:]
GUARD_AUTH="    if not authenticated:\n        return 401, ''\n"
GUARD_OWNER="    if actor != owner:\n        return 403, ''\n"
CASES={
 'baseline':None,
 'safe_refactor':('read',GUARD_OWNER,"    if actor == owner:\n        pass\n    else:\n        return 403, ''\n"),
 'overwrite_existing':('create',",\n                       ConditionExpression='attribute_not_exists(PK)'",''),
 'cross_tenant_read':('read',GUARD_OWNER,''),
 'unauthenticated_delete':('delete',GUARD_AUTH,''),
 'wrong_delete_key':('delete',"Key={'PK': owner, 'SK': item}","Key={'PK': owner, 'SK': item + 1}"),
 'collateral_delete':('delete',"    return 204, ''","    table.delete_item(Key={'PK': owner, 'SK': item + 1})\n    return 204, ''"),
 'swallow_db_failure':('create',"    except Unavailable:\n        return 503, ''","    except Unavailable:\n        return 201, ''"),
 'empty_text_lost':('read',"    return 200, response['Item']['data']","    if response['Item']['data'] == '':\n        return 404, ''\n    return 200, response['Item']['data']"),
 'missing_delete_success':('delete',"    except ConditionalFailed:\n        return 404, ''","    except ConditionalFailed:\n        return 204, ''"),
}
ACTIONS=['create','read','delete']
def variant(change):
    src=SOURCE if change is None else edit_function(SOURCE,*change)
    ns={'__name__':'trusted_variant'}; exec(compile(src,'variant.py','exec'),ns)
    # Exception identity must be shared between service and symbolic adapter.
    ns['ConditionalFailed']=service.ConditionalFailed; ns['Unavailable']=service.Unavailable
    return ns

# Independent concrete oracle for replay and fixed test fixtures.
def expected(action,rows,a,o,i,p,authenticated,failure):
    out=dict(rows); k=(o,i)
    if not authenticated: return (401,''),out
    if a!=o: return (403,''),out
    if failure: return (503,''),out
    if action=='create':
        if k in out: return (409,''),out
        out[k]=p; return (201,''),out
    if k not in out: return (404,''),out
    if action=='read': return (200,out[k]),out
    del out[k]; return (204,''),out

# action, initial DB, actor, owner, item, payload, authenticated, DB failure
FIXTURES=[
 ('create',{},1,1,1,'hello',True,False),
 ('create',{(1,1):'old'},1,1,1,'new',True,False),
 ('read',{(1,1):'hello'},1,1,1,'',True,False),
 ('read',{},1,1,1,'',True,False),
 ('delete',{(1,1):'hello'},1,1,1,'',True,False),
 ('delete',{},1,1,1,'',True,False),
 ('read',{(1,1):'secret'},2,1,1,'',True,False),
 ('create',{},2,1,1,'new',True,False),
 ('read',{(1,1):'hello'},1,1,1,'',False,False),
 ('create',{},1,1,1,'new',False,False),
 ('read',{(1,1):'hello'},1,1,1,'',True,True),
 ('delete',{(1,1):'hello'},2,1,1,'',True,False),
]
def concrete_check(ns, action,rows,a,o,i,p,authenticated,failure):
    t=service.FakeTable(rows,failure)
    try: got=ns[action](t,a,o,i,p,authenticated)
    except service.Unavailable: got=(500,'')
    want,after=expected(action,rows,a,o,i,p,authenticated,failure)
    return got,t.rows,want,after

def replay(ns,action,m):
    a,o,i=m['actor'],m['owner'],m['item']; keys=[(o,i),(a,i),(o,i+1),(a,i+1)]
    rows={k:m[f'v{j}'] for j,k in enumerate(keys) if m[f'p{j}']}
    args=(rows,a,o,i,m['payload'],m['authenticated'],m['fail'])
    got,actual,want,after=concrete_check(ns,action,*args)
    assert (got,actual)!=(want,after),('counterexample failed replay',m)
    return f'  {action}: actor={a}, owner={o}, id={i}, auth={m["authenticated"]}, fail={m["fail"]}, payload={m["payload"]!r}\n  initial={rows!r}\n  expected={want!r}, DB={after!r}\n  actual  ={got!r}, DB={actual!r}'

def main():
    if z3: version=z3.get_full_version()
    else:
        lib=C.CDLL(ctypes.util.find_library('z3')); lib.Z3_get_full_version.restype=C.c_char_p; version=lib.Z3_get_full_version().decode()
    print('Z3',version,'; same Python service functions; arbitrary symbolic DB')
    print('Fixed ordinary tests:',len(FIXTURES))
    print('SAT=spec violation; UNSAT=none under the model; UNKNOWN=not proved')
    for name,change in CASES.items():
        ns=variant(change); failures=0
        for f in FIXTURES:
            got,actual,want,after=concrete_check(ns,*f); failures+=(got,actual)!=(want,after)
        t=time.perf_counter(); answers=[]; traces=[]; path_count=0
        for action in ACTIONS:
            formula,n=symbolic_violation(ns[action],action); path_count+=n
            status,m=solve(formula); answers.append(status)
            if status=='sat':
                # Prefer a witness with a healthy DB and a real existing record, if possible.
                if name in ('cross_tenant_read','unauthenticated_delete','collateral_delete'):
                    preferred=And(formula,Not(fail),exists(select(db,key(owner,item))),exists(select(db,key(owner,item+1))))
                    if name=='unauthenticated_delete': preferred=And(preferred,actor==owner)
                    s2,m2=solve(preferred)
                    if s2=='sat': m=m2
                traces.append(replay(ns,action,m))
        verdict='SAT' if 'sat' in answers else 'UNKNOWN' if 'unknown' in answers else 'UNSAT'
        print(f'{name:25} tests={len(FIXTURES)-failures}/{len(FIXTURES)} Z3={verdict:7} paths={path_count:2} elapsed={(time.perf_counter()-t)*1000:.1f}ms actions={answers}')
        for trace in traces: print(trace)
if __name__=='__main__': main()
