"""Option input qualification through native DataRepository requests and visitors."""
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
from algoLibs.market_data.types import DataRequest, utc, encode
from algoLibs.backtest.option_types import OptionContract, OptionRunSpec


def resolve_option_spec(raw,data_id,code_id):
    values=dict(raw)
    if values.pop('schema')!='funded-options-v1':raise ValueError('Unsupported option spec schema')
    values['contracts']=tuple(OptionContract(**c) for c in values['contracts'])
    seconds=values.pop('interval_seconds')
    if type(seconds) is not int or seconds<=0:raise ValueError('Positive integer interval_seconds required')
    return OptionRunSpec(**values,interval=timedelta(seconds=seconds),data_id=data_id,code_id=code_id)

class QualifiedOptionSource:
    """Small prepared view; all backend access stays behind repository visitors."""
    def __init__(self,repository,spec,history_start=None):
        self.repository=repository;self.spec=spec;self.read_audit=[];self.rows={};self.data_id=spec.data_id
        start,end=utc(history_start) if history_start is not None else spec.start,spec.end+timedelta(microseconds=1)
        if start>spec.start:raise ValueError('Feature history cannot start after the trading window')
        self.requests=[DataRequest('public.instrument',filters={'instrument_id':sorted({c.instrument_id for c in spec.contracts}|{c.underlying_id for c in spec.contracts})}),DataRequest('public.venue_instrument',filters={'instrument_id':sorted({c.instrument_id for c in spec.contracts}|{c.underlying_id for c in spec.contracts})})]
        identities=sorted({(c.instrument_id,c.venue_id) for c in spec.contracts}|{(c.underlying_id,c.underlying_venue_id) for c in spec.contracts})
        self.requests += [DataRequest('public.md_delivery_price',start,end,filters={'instrument_id':c.instrument_id,'venue_id':c.venue_id}) for c in spec.contracts if c.expiry<=spec.end]
        self.requests += [DataRequest('live.quote',start,end,filters={'instrument_id':i,'venue_id':v},time_basis='available') for i,v in identities]
        for req in self.requests:
            records=[r for batch in repository.query(req) for r in batch]
            self.rows.setdefault(req.dataset,[]).extend(records)
            self.read_audit.append(dict(request=encode(req.__dict__),rows=len(records)))
        asset_ids=sorted({row[k] for name in ('public.instrument','public.venue_instrument') for row in self.rows[name] for k in ('asset_quote_id','settle_ccy_id','price_ccy_id') if row.get(k) is not None})
        if asset_ids:
            request=DataRequest('public.asset',filters={'asset_id':asset_ids});self.requests.append(request)
            records=[r for batch in repository.query(request) for r in batch];self.rows[request.dataset]=records
            self.read_audit.append(dict(request=encode(request.__dict__),rows=len(records)))
        for contract in spec.contracts:
            ins=[r for r in self.rows['public.instrument'] if r['instrument_id']==contract.instrument_id]
            vi=[r for r in self.rows['public.venue_instrument'] if (r['instrument_id'],r['venue_id'])==(contract.instrument_id,contract.venue_id)]
            if len(ins)!=1 or len(vi)!=1:raise ValueError('Unique canonical option metadata required')
            row=ins[0]
            underlying=[r for r in self.rows['public.instrument'] if r['instrument_id']==contract.underlying_id]
            underlying_venue=[r for r in self.rows['public.venue_instrument'] if (r['instrument_id'],r['venue_id'])==(contract.underlying_id,contract.underlying_venue_id)]
            if len(underlying)!=1 or len(underlying_venue)!=1:raise ValueError('Canonical underlying identity required')
            currency_ids=[row.get('asset_quote_id'),row.get('settle_ccy_id'),vi[0].get('price_ccy_id'),underlying[0].get('asset_quote_id'),underlying_venue[0].get('price_ccy_id')]
            for identity in currency_ids:
                assets=[a for a in self.rows.get('public.asset',[]) if a['asset_id']==identity]
                if len(assets)!=1 or assets[0]['symbol']!=contract.currency:raise ValueError('Canonical currency conflicts with single-currency option profile')
            required_until=min(spec.end,contract.expiry)
            for evidence in (row,vi[0],underlying[0],underlying_venue[0]):
                if evidence.get('created_at') is not None and utc(evidence['created_at'])>spec.start:raise ValueError('Future canonical metadata knowledge time')
                if evidence.get('listed_ts') is not None and utc(evidence['listed_ts'])>spec.start:raise ValueError('Canonical instrument not listed at run start')
                if evidence.get('delisted_ts') is not None and utc(evidence['delisted_ts'])<required_until:raise ValueError('Canonical lifetime does not cover the trading window')
            expected={'option_type':contract.right,'strike':contract.strike,'expiry_ts':contract.expiry,'exercise_style':contract.style,'underlying_instrument_id':contract.underlying_id,'contract_size':contract.multiplier,'lot_size':contract.quantity_step,'tick_size':contract.tick_size}
            if any(row.get(k)!=v for k,v in expected.items()) or str(row.get('instrument_class')).upper()!='OPTION':raise ValueError('Canonical contract terms conflict')
            venue=vi[0]
            feeder_id=venue.get('feeder_instrument_id')
            if feeder_id is not None:
                request=DataRequest('feeder.instrument_definition',filters={'instrument_id':feeder_id})
                if request not in self.requests:
                    self.requests.append(request)
                    records=[r for batch in repository.query(request) for r in batch]
                    self.rows.setdefault(request.dataset,[]).extend(records)
                    self.read_audit.append(dict(request=encode(request.__dict__),rows=len(records)))
                feed=[r for r in self.rows[request.dataset] if r['instrument_id']==feeder_id]
                if len(feed)!=1:raise ValueError('Unique feeder contract evidence required')
                feed=feed[0];mantissa=feed.get('contract_multiplier_mantissa');exponent=feed.get('contract_multiplier_exponent')
                if (type(mantissa) is not int or type(exponent) is not int or abs(exponent)>24
                    or Decimal(mantissa)*(Decimal(10)**exponent)!=contract.multiplier
                    or feed.get('venue_symbol')!=contract.symbol or str(feed.get('canonical_id'))!=str(contract.instrument_id)
                    or feed.get('updated_at') is None or feed['updated_at']>spec.start):raise ValueError('Feeder multiplier/identity or knowledge time conflicts')
                _validate_feeder_terms(feed,contract,row,underlying_venue[0])
                for key,expected_value in {'exercise_style':contract.style,'option_type':contract.right,'linearity':contract.linearity,'quote_currency':contract.currency}.items():
                    if feed.get(key) is not None and feed[key]!=expected_value:raise ValueError('Feeder contract terms conflict')
            if venue['venue_symbol']!=contract.symbol or any(venue.get(k) is not None and venue[k]!=v for k,v in {'contract_size':contract.multiplier,'lot_size':contract.quantity_step,'tick_size':contract.tick_size}.items()):raise ValueError('Venue contract terms conflict')
        if spec.hedge_policy is not None:
            for instrument in spec.hedge_policy.instruments:
                canonical=next(r for r in self.rows['public.instrument'] if r['instrument_id']==instrument.instrument_id)
                venue=next(r for r in self.rows['public.venue_instrument'] if (r['instrument_id'],r['venue_id'])==(instrument.instrument_id,instrument.venue_id))
                if canonical.get('instrument_class')!='EQUITY' or venue['venue_symbol']!=instrument.symbol or any(row.get(k)!=v for row in (canonical,venue) for k,v in {'contract_size':instrument.multiplier,'lot_size':instrument.quantity_step,'tick_size':instrument.tick_size}.items()):raise ValueError('Canonical cash-equity hedge economics conflict')
                for row in (canonical,venue):
                    if row.get('delisted_ts') is not None and utc(row['delisted_ts'])<spec.end:raise ValueError('Hedge listing does not cover trading window')
                assets=[a for a in self.rows.get('public.asset',[]) if a['asset_id']==canonical.get('settle_ccy_id')]
                if len(assets)!=1 or assets[0]['symbol']!=instrument.currency:raise ValueError('Hedge settlement currency conflicts')
        records=sorted(self.rows['live.quote'],key=lambda r:(max(r['ts'],r.get('recv_ts') or r['ts']),r['instrument_id'],r['venue_id'],r.get('feed_epoch') or 0,r.get('feed_seq') or 0))
        self.events=[(max(r['ts'],r.get('recv_ts') or r['ts']),r) for r in records]+[(r['ts'],r) for r in self.rows.get('public.md_delivery_price',[])]
        self.events.sort(key=lambda x:(x[0],x[1]['instrument_id'],x[1]['venue_id']))
        self.data_id='sha256:'+hashlib.sha256(json.dumps(encode(self.rows),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _validate_feeder_terms(feed, contract, canonical, underlying_venue):
    """Compare supplied wire economics only with explicit scale/epoch rules."""
    def scaled(field, scale_field, expected):
        value=feed.get(field)
        if value is None:return
        exponent=feed.get(scale_field)
        if type(value) is not int or type(exponent) is not int or abs(exponent)>24:
            raise ValueError('Feeder numeric scale required: '+field)
        if Decimal(value)*(Decimal(10)**exponent)!=expected:
            raise ValueError('Feeder scaled contract terms conflict: '+field)
    scaled('strike','price_scale_exponent',contract.strike)
    scaled('tick_size','price_scale_exponent',contract.tick_size)
    scaled('step_size','size_scale_exponent',contract.quantity_step)
    timestamp=feed.get('expiry_timestamp')
    if timestamp is not None:
        units={'seconds':Decimal(1000000),'milliseconds':Decimal(1000),'microseconds':Decimal(1),'nanoseconds':Decimal('.001')}
        if type(timestamp) is not int or contract.feeder_expiry_unit not in units:
            raise ValueError('Explicit feeder expiry timestamp unit required')
        delta=contract.expiry-utc('1970-01-01T00:00:00+00:00')
        micros=(delta.days*86400+delta.seconds)*1000000+delta.microseconds
        if Decimal(timestamp)*units[contract.feeder_expiry_unit]!=micros:
            raise ValueError('Feeder expiry conflicts with contract')
    if feed.get('underlying_instrument_id') is not None:
        expected=underlying_venue.get('feeder_instrument_id')
        if expected is None or feed['underlying_instrument_id']!=expected:
            raise ValueError('Feeder underlying mapping conflicts or is unverifiable')
    for field in ('underlying_kind','underlying_index'):
        if feed.get(field) is not None and feed[field]!=canonical.get(field):
            raise ValueError('Feeder underlying terms conflict: '+field)
    if feed.get('contract_type') is not None:
        expected=canonical.get('contract_type')
        if (expected is not None and feed['contract_type']!=expected) or (expected is None and feed['contract_type'].lower()!='option'):
            raise ValueError('Feeder contract type conflicts or is unsupported')
