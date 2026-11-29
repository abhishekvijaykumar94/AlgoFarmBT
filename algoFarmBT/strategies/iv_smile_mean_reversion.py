"""Declared same-expiry smile residuals; decisions use the existing account."""
from dataclasses import dataclass,asdict
from datetime import timedelta
from decimal import Decimal,localcontext,ROUND_HALF_EVEN
from functools import wraps
import math
import hashlib
import json
import pandas as pd
from algoLibs.backtest.types import number
from algoLibs.backtest.option_types import ContractTarget
from algoLibs.calculators.vectorized_greek_calculator import VectorizedGreekCalculator
from algoLibs.market_data.types import utc,encode
from algoLibs.strategies.core_trading_strategy import CoreTradingStrategy

def _model_precision(method):
    @wraps(method)
    def calculate(*args,**kwargs):
        with localcontext() as context:
            context.prec=80;context.rounding=ROUND_HALF_EVEN
            return method(*args,**kwargs)
    return calculate

@dataclass(frozen=True)
class SmileRecipe:
    schema: str
    name: str
    candidate_symbols: tuple
    reference_symbols: tuple
    reference_model: str
    coordinate: str
    peer_exclusion: str
    weighting: str
    outlier_policy: str
    minimum_peers: int
    warmup_frames: int
    refit_every_frames: int
    entry_residual: Decimal
    exit_residual: Decimal
    contracts: Decimal
    max_positions: int
    stop_loss_fraction: Decimal
    max_hold_seconds: int
    min_time_to_expiry_seconds: int
    roll_before_expiry_seconds: int
    expiry_rule: str
    tie_break: str
    execution_delay_seconds: int
    cancel_after_seconds: int
    max_quote_age_seconds: int
    max_frame_skew_seconds: int
    pricing_model: str
    price_source: str
    risk_free_rate: Decimal
    dividend_yield: Decimal
    curve_observed_at: object
    curve_source: str
    fold_end_policy: str

    def __post_init__(self):
        supported=dict(schema='iv-smile-residual-v1',reference_model='quadratic_iv_log_moneyness_v1',coordinate='log_strike_over_spot',peer_exclusion='leave_candidate_out',weighting='equal',outlier_policy='reject_invalid_only',max_positions=1,refit_every_frames=1,expiry_rule='nearest_eligible_expiry',tie_break='expiry_then_symbol',pricing_model='black_scholes_merton',price_source='mid',fold_end_policy='mark_open_positions_independent_reset')
        if self.schema=='iv-smile-relative-value-v1':supported.update(schema='iv-smile-relative-value-v1',max_positions=2)
        if any(type(getattr(self,k)) is not type(v) or getattr(self,k)!=v for k,v in supported.items()):raise ValueError('Unsupported smile recipe implementation or policy')
        for name in ('candidate_symbols','reference_symbols'):
            values=getattr(self,name)
            if not isinstance(values,(list,tuple)) or not values or any(not isinstance(s,str) or not s for s in values) or len(set(values))!=len(values):raise ValueError('Unique explicit smile universe required')
            object.__setattr__(self,name,tuple(values))
        for name in ('entry_residual','exit_residual','contracts','stop_loss_fraction','risk_free_rate','dividend_yield'):object.__setattr__(self,name,number(getattr(self,name)))
        for name in ('minimum_peers','warmup_frames','max_hold_seconds','min_time_to_expiry_seconds','roll_before_expiry_seconds','execution_delay_seconds','cancel_after_seconds','max_quote_age_seconds','max_frame_skew_seconds'):
            if type(getattr(self,name)) is not int or getattr(self,name)<0:raise ValueError('Nonnegative integer smile timing/count required')
        if self.minimum_peers<3 or self.warmup_frames<1 or self.execution_delay_seconds<1 or self.cancel_after_seconds<=self.execution_delay_seconds:raise ValueError('Invalid fit, warmup or delayed execution settings')
        if not 0<=self.exit_residual<self.entry_residual or self.contracts<=0 or not 0<self.stop_loss_fraction<=1 or self.max_hold_seconds<1 or self.roll_before_expiry_seconds<self.min_time_to_expiry_seconds:raise ValueError('Invalid smile thresholds, sizing or lifetime settings')
        if any(not isinstance(v,str) or not v.strip() for v in (self.name,self.curve_source)):raise ValueError('Explicit recipe and curve identity required')
        object.__setattr__(self,'curve_observed_at',utc(self.curve_observed_at))

    @property
    def warmup_bars(self):return self.warmup_frames


def resolve_smile_recipe(raw):return SmileRecipe(**raw)


def _quadratic(points):
    """Equal-weight normal equations, deterministic Decimal pivot elimination."""
    with localcontext() as ctx:
        ctx.prec=50
        sums=[sum(((x**n if n else Decimal(1)) for x,y in points),Decimal(0)) for n in range(5)]
        a=[[sums[i+j] for j in range(3)]+[sum((y*(x**i if i else Decimal(1)) for x,y in points),Decimal(0))] for i in range(3)]
        for col in range(3):
            pivot=max(range(col,3),key=lambda i:abs(a[i][col]));a[col],a[pivot]=a[pivot],a[col]
            if abs(a[col][col])<Decimal('1e-30'):raise ValueError('Degenerate peer coordinates')
            divisor=a[col][col];a[col]=[v/divisor for v in a[col]]
            for i in range(3):
                if i!=col:
                    factor=a[i][col];a[i]=[v-factor*w for v,w in zip(a[i],a[col])]
        return tuple(a[i][3] for i in range(3))

class IVSmileMeanReversionStrategy(CoreTradingStrategy):
    def __init__(self,recipe,spec):
        super().__init__(recipe.name,True,recipe.warmup_frames)
        self.recipe=recipe;self.spec=spec;self.contracts={c.symbol:c for c in spec.contracts}
        if set(recipe.candidate_symbols+recipe.reference_symbols)-set(self.contracts):raise ValueError('Recipe symbols must be declared option contracts')
        if recipe.curve_observed_at>spec.start:raise ValueError('Future curve knowledge cannot enter a smile run')
        if any(recipe.contracts%self.contracts[s].quantity_step for s in recipe.candidate_symbols):raise ValueError('Smile quantity violates contract increment')
        if recipe.schema=='iv-smile-relative-value-v1' and spec.package_policy is None:raise ValueError('Relative value requires explicit package, capital and hedge policy')
        if recipe.schema=='iv-smile-relative-value-v1' and any(self.contracts[s].right not in spec.capital_policy.admitted_short_rights or not spec.hedge_covers(self.contracts[s]) for s in recipe.candidate_symbols):raise ValueError('Relative-value candidate lacks supported short capital or hedge admission')
        self.package_id=None;self.package_legs={};self.roll_parent=None;self.roll_expiry=None
        self.calculator=VectorizedGreekCalculator(risk_free_rate=float(recipe.risk_free_rate),max_underlying_age=str(max(1,recipe.max_quote_age_seconds))+'s',pricing_model=recipe.pricing_model,dividend_yield=float(recipe.dividend_yield))
        self.frames=0;self.sequence=0;self.trace=[];self.decisions=[];self.opened_at={};self.exposures=[];self.attribution=[];self.previous=None

    @_model_precision
    def apply_indicators(self,frame):
        self.frames+=1;r=self.recipe;time=frame['time'];quotes=frame['quotes'];analytics={};reasons={}
        for symbol,c in self.contracts.items():
            q=quotes.get((c.instrument_id,c.venue_id));u=quotes.get((c.underlying_id,c.underlying_venue_id))
            if q is None or u is None or time>=c.expiry:reasons[symbol]='missing_or_expired';continue
            if any(time-row['ts']>timedelta(seconds=r.max_quote_age_seconds) for row in (q,u)) or abs((q['ts']-u['ts']).total_seconds())>r.max_frame_skew_seconds:reasons[symbol]='stale_or_unsynchronized';continue
            try:
                bid,ask,spot=(number(q['bid_px']),number(q['ask_px']),number(u['mark_px']))
                if bid<0 or ask<=bid or spot<=0:raise ValueError('Invalid executable pair')
                result=self.calculator.calculate_contract(pd.DataFrame([dict(time=time,last_traded_price=(bid+ask)/2)]),pd.DataFrame([dict(time=time,last_traded_price=spot)]),dict(symbol=symbol,strike=str(c.strike),expiry=c.expiry.isoformat(),option_type=c.right))
                if result.empty:raise ValueError('Invalid pricing inversion')
                row=result.iloc[0]
                if any(not math.isfinite(float(row[n])) for n in ('impliedVolatility','delta','gamma','vega','theta','rho')) or not 0<float(row['impliedVolatility'])<=5:raise ValueError('Invalid IV or Greeks')
                analytics[symbol]=dict(pricing_assumptions=row['assumptions'],input_provenance=dict(row['input_provenance'],price_source=r.price_source,curve_source=r.curve_source,curve_observed_at=r.curve_observed_at,contract=asdict(c),option_quote=dict(q),underlying_quote=dict(u)),iv=Decimal(str(row['impliedVolatility'])),x=(c.strike/spot).ln(),spot=spot,quote_time=q['ts'],available_at=max(q['ts'],q.get('recv_ts') or q['ts']),mid=(bid+ask)/2,**{n:Decimal(str(row[n])) for n in ('delta','gamma','vega','theta','rho')})
            except (ValueError,TypeError,KeyError,ArithmeticError):reasons[symbol]='invalid_iv_or_inputs'
        points=[]
        for symbol in r.candidate_symbols:
            c=self.contracts[symbol];value=analytics.get(symbol)
            peers=[(s,analytics[s]) for s in r.reference_symbols if s!=symbol and s in analytics and (self.contracts[s].underlying_id,self.contracts[s].expiry,self.contracts[s].right)==(c.underlying_id,c.expiry,c.right)]
            reason=reasons.get(symbol)
            coefficients=None;reference=None
            if value is not None and len(peers)>=r.minimum_peers and len({p['x'] for s,p in peers})>=3:
                try:
                    coefficients=_quadratic([(p['x'],p['iv']) for s,p in peers]);x=value['x'];reference=coefficients[0]+coefficients[1]*x+coefficients[2]*x*x
                    if not 0<reference<=5:raise ValueError('Invalid fitted IV')
                except (ValueError,ArithmeticError):reason='invalid_reference_fit';reference=None
            elif not reason:reason='insufficient_peers'
            fit_inputs=[dict(symbol=s,weight=Decimal(1),**p) for s,p in peers]
            fit_sha=hashlib.sha256(json.dumps(encode(fit_inputs),sort_keys=True,separators=(',',':')).encode()).hexdigest()
            point=dict(fit_inputs=fit_inputs,fit_input_sha256=fit_sha,time=time,symbol=symbol,peer_symbols=[s for s,p in peers],coefficients=coefficients,reference_iv=reference,residual=value['iv']-reference if reference is not None else None,reason=reason,units=dict(iv='annual_decimal',coordinate=r.coordinate,vega='per_unit_per_volatility_percentage_point',theta='per_unit_per_calendar_day'),**(value or {}))
            self.trace.append(point);points.append(point)
        return dict(frame=frame,points=points,analytics=analytics)

    @_model_precision
    def generate_signal(self,features,*,account_view):
        if self.recipe.schema=='iv-smile-relative-value-v1':return self._generate_package_signal(features,account_view)
        r=self.recipe;frame=features['frame'];time=frame['time'];positions=dict((s,q) for s,q,basis in account_view['positions']);held=[s for s,q in positions.items() if q>0]
        self._observe(features,account_view)
        self.opened_at={s:self.opened_at.get(s,time) for s in held}
        if time>=frame['end']:
            self.decisions.append(dict(time=time,reason='terminal_mark_no_liquidation',actual_positions=tuple(account_view['positions'])));return []
        if self.frames<r.warmup_frames:
            self.decisions.append(dict(time=time,reason='warmup',actual_positions=tuple(account_view['positions'])));return []
        if account_view['pending']:
            self.decisions.append(dict(time=time,reason='pending_execution',pending=account_view['pending'],actual_positions=tuple(account_view['positions'])));return []
        selected=None;reason=None;quantity=None
        basis={s:b for s,q,b in account_view['positions']}
        for symbol in held:
            q=frame['quotes'].get((self.contracts[symbol].instrument_id,self.contracts[symbol].venue_id))
            if q is not None and time-q['ts']<=timedelta(seconds=r.max_quote_age_seconds) and number(q['bid_px'])*positions[symbol]*self.contracts[symbol].multiplier<=basis[symbol]*(1-r.stop_loss_fraction):
                selected=symbol;quantity=Decimal(0);reason='stop_exit';break
            if self.contracts[symbol].expiry-time<=timedelta(seconds=r.roll_before_expiry_seconds):
                selected=symbol;quantity=Decimal(0);reason='roll_exit';break
            if time-self.opened_at[symbol]>=timedelta(seconds=r.max_hold_seconds):
                selected=symbol;quantity=Decimal(0);reason='time_exit';break
        for point in features['points']:
            if selected is None and point['symbol'] in held and point['residual'] is not None and point['residual']>=-r.exit_residual:
                selected=point['symbol'];quantity=Decimal(0);reason='convergence_exit';break
        entry_window=timedelta(seconds=max(r.min_time_to_expiry_seconds,r.roll_before_expiry_seconds))
        entry_delay=timedelta(seconds=r.execution_delay_seconds)
        if not held:
            eligible=[p for p in features['points'] if p['residual'] is not None and p['residual']<=-r.entry_residual and self.contracts[p['symbol']].expiry-time>entry_window+entry_delay]
            if eligible:
                point=min(eligible,key=lambda p:(self.contracts[p['symbol']].expiry,p['symbol']));selected=point['symbol'];quantity=r.contracts;reason='cheap_entry'
        if selected is None:
            self.decisions.append(dict(time=time,reason='holding_awaiting_exit' if held else 'no_eligible_residual',point_reasons=[dict(symbol=p['symbol'],reason=p['reason'] or ('entry_window_closed' if self.contracts[p['symbol']].expiry-time<=entry_window+entry_delay else 'residual_outside_entry')) for p in features['points']],actual_positions=tuple(account_view['positions'])));return []
        earliest=time+timedelta(seconds=r.execution_delay_seconds);expires=min(time+timedelta(seconds=r.cancel_after_seconds),frame['end'],self.contracts[selected].expiry)
        if quantity>0:expires=min(expires,self.contracts[selected].expiry-entry_window)
        if earliest>=expires:
            self.decisions.append(dict(time=time,symbol=selected,reason='censored_at_boundary',proposed_reason=reason,actual_positions=tuple(account_view['positions'])));return []
        self.sequence+=1;target=ContractTarget('smile-%06d'%self.sequence,selected,time,earliest,expires,quantity)
        self.decisions.append(dict(time=time,symbol=selected,contracts=quantity,reason=reason,actual_positions=tuple(account_view['positions']),target=asdict(target)))
        return [target]

    def _generate_package_signal(self,features,account_view):
        r=self.recipe;frame=features['frame'];time=frame['time'];positions={s:q for s,q,b in account_view['positions'] if q}
        self._observe(features,account_view)
        self.opened_at={s:self.opened_at.get(s,time) for s in positions}
        if time>=frame['end'] or self.frames<r.warmup_frames or (account_view['pending'] and not account_view['package_pending_entry']):return []
        points={p['symbol']:p for p in features['points']};reason=None;legs=[]
        if positions:
            bases={s:b for s,q,b in account_view['positions']};stop=False
            for symbol,quantity in positions.items():
                quote=frame['quotes'].get((self.contracts[symbol].instrument_id,self.contracts[symbol].venue_id))
                if quote is not None and time-quote['ts']<=timedelta(seconds=r.max_quote_age_seconds):
                    liquidation=number(quote['bid_px' if quantity>0 else 'ask_px'])*abs(quantity)*self.contracts[symbol].multiplier
                    stop=stop or (liquidation<=bases[symbol]*(1-r.stop_loss_fraction) if quantity>0 else liquidation>=bases[symbol]+abs(bases[symbol])*r.stop_loss_fraction)
            if stop:
                reason='package_stop_exit';legs=[(s,Decimal(0),self.package_legs[s]) for s in positions]
            elif any(self.contracts[s].expiry-time<=timedelta(seconds=r.roll_before_expiry_seconds) for s in positions):
                reason='package_roll_exit';legs=[(s,Decimal(0),self.package_legs[s]) for s in positions]
            elif any(time-self.opened_at[s]>=timedelta(seconds=r.max_hold_seconds) for s in positions):
                reason='package_time_exit';legs=[(s,Decimal(0),self.package_legs[s]) for s in positions]
            elif all(s in points and points[s]['residual'] is not None and (points[s]['residual']>=-r.exit_residual if q>0 else points[s]['residual']<=r.exit_residual) for s,q in positions.items()):
                reason='package_convergence_exit';legs=[(s,Decimal(0),self.package_legs[s]) for s in positions]
        else:
            if account_view['pending'] or not account_view['package_entry_allowed']:return []
            window=timedelta(seconds=max(r.min_time_to_expiry_seconds,r.roll_before_expiry_seconds)+r.execution_delay_seconds)
            eligible=[p for p in features['points'] if p['residual'] is not None and self.contracts[p['symbol']].expiry-time>window and (self.roll_expiry is None or self.contracts[p['symbol']].expiry>self.roll_expiry)]
            pairs=[]
            for cheap in eligible:
                for rich in eligible:
                    c=self.contracts[cheap['symbol']];h=self.contracts[rich['symbol']]
                    if cheap['residual']<=-r.entry_residual and rich['residual']>=r.entry_residual and (c.underlying_id,c.underlying_venue_id,c.expiry,c.right)==(h.underlying_id,h.underlying_venue_id,h.expiry,h.right):pairs.append((c.expiry,cheap['symbol'],rich['symbol']))
            if pairs:
                expiry,cheap,rich=min(pairs);reason='rich_cheap_package_roll_entry' if self.roll_parent is not None else 'rich_cheap_package_entry';legs=[(cheap,r.contracts,'cheap'),(rich,-r.contracts,'rich')]
        if not legs:return []
        entry=reason in ('rich_cheap_package_entry','rich_cheap_package_roll_entry')
        earliest=time+timedelta(seconds=r.execution_delay_seconds);expires=min(time+timedelta(seconds=r.cancel_after_seconds),frame['end'],*(self.contracts[s].expiry for s,q,l in legs))
        if entry:expires=min(expires,*(self.contracts[s].expiry-timedelta(seconds=max(r.min_time_to_expiry_seconds,r.roll_before_expiry_seconds)) for s,q,l in legs))
        if earliest>=expires:
            self.decisions.append(dict(time=time,reason='censored_at_boundary',proposed_reason=reason,package_id=self.package_id,actual_positions=account_view['positions']));return []
        self.sequence+=1;group='smile-group-%06d'%self.sequence
        if entry:self.package_id=group;self.package_legs={s:l for s,q,l in legs}
        action='roll_entry' if reason=='rich_cheap_package_roll_entry' else 'entry' if entry else 'roll_exit' if reason=='package_roll_exit' else 'exit'
        related=self.roll_parent if action=='roll_entry' else None if entry else self.package_id
        targets=[ContractTarget(group+'-'+leg,s,time,earliest,expires,q,group,self.package_id,leg,action,related) for s,q,leg in legs]
        if action=='roll_exit':self.roll_parent=group;self.roll_expiry=max(self.contracts[s].expiry for s,q,l in legs)
        elif action=='roll_entry':self.roll_parent=None
        self.decisions.append(dict(time=time,reason=reason,group_id=group,package_id=self.package_id,actual_positions=account_view['positions'],targets=[asdict(t) for t in targets]))
        return targets

    @_model_precision
    def _observe(self,features,account_view):
        # Diagnostic attribution only. Portfolio's NAV is authoritative.
        time=features['frame']['time'];analytics=features['analytics'];positions=[]
        names=('delta','gamma','vega','theta','rho');totals={n:Decimal(0) for n in names};missing=[]
        for symbol,quantity,basis in account_view['positions']:
            if not quantity:continue
            value=analytics.get(symbol);multiplier=self.contracts[symbol].multiplier
            positions.append(dict(symbol=symbol,quantity=quantity,cost_basis=basis,multiplier=multiplier,analytics=value))
            if value is None:missing.append(symbol)
            else:
                for name in names:totals[name]+=value[name]*quantity*multiplier
        self.exposures.append(dict(time=time,positions=positions,missing_analytics=missing,**{k:None if missing else v for k,v in totals.items()}))
        previous=self.previous
        with localcontext() as ctx:
            ctx.prec=80
            exact=account_view['equity']-(previous['equity'] if previous else self.spec.initial_cash)
            fees=account_view['total_fees']-(previous['fees'] if previous else Decimal(0))
            parts={n:Decimal(0) for n in names};unavailable=[]
            if previous:
                days=Decimal(str((time-previous['time']).total_seconds()))/86400
                for symbol,quantity,basis in previous['positions']:
                    if not quantity:continue
                    old=previous['analytics'].get(symbol);new=analytics.get(symbol)
                    if old is None or new is None:unavailable.append(symbol);continue
                    scale=quantity*self.contracts[symbol].multiplier;change=new['spot']-old['spot']
                    parts['delta']+=scale*old['delta']*change
                    parts['gamma']+=scale*old['gamma']*change*change/2
                    parts['vega']+=scale*old['vega']*(new['iv']-old['iv'])*100
                    parts['theta']+=scale*old['theta']*days
                    # This v1 model explicitly uses constant frozen rates/carry.
            approximate=None if unavailable else sum(parts.values(),Decimal(0))
            self.attribution.append(dict(time=time,exact_nav_change=exact,fees=fees,approximate_greek_pnl=approximate,residual=exact-approximate if approximate is not None else None,components=parts,unavailable_symbols=unavailable,convention='Prior actual holdings and prior Greeks; fees/spread/fills, settlement, nonlinear and missing-model effects remain in residual; not an accounting ledger'))
        self.previous=dict(time=time,equity=account_view['equity'],fees=account_view['total_fees'],positions=account_view['positions'],analytics=analytics)

    def report(self):return dict(schema='iv-smile-trace-v1',recipe=asdict(self.recipe),points=self.trace,decisions=self.decisions,exposures=self.exposures,attribution=self.attribution,units=dict(iv='annual_decimal',delta='premium_per_spot_unit_times_contracts_multiplier',gamma='premium_per_spot_unit_squared_times_contracts_multiplier',vega='currency_per_volatility_percentage_point',theta='currency_per_calendar_day',rho='currency_per_rate_percentage_point'),interpretation='Shared option-and-underlying account P&L; option Greek approximation retains an explicit account residual, including hedge and financing effects; not isolated volatility alpha' if self.spec.hedge_policy is not None else 'Unhedged option premium returns; not isolated volatility alpha')
