"""Quote-profile example; native bars/options/funding use algoFarmBT.data.

Set MARKET_DATA_READ_URL and MARKET_DATA_VENUE. This equity portfolio example
requires real bid/ask and last-price observations; it does not model derivatives.
"""
import argparse
from datetime import datetime
import json
from pathlib import Path
import algoLibs as libs
from algoLibs.market_data import MarketDataReader
from algoLibs.market_data.compat import TimescaleDBClientManager
from algoLibs.market_data.quotes import QuoteDataSource
from algoFarmBT.strategies import MovingAverageStrategy
from .run_registry import tracked_run, execution_complete, finish_without_export, pin_publication, bind_stage


def main(argv=None, *, data_source=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', required=True, help='UTC ISO timestamp including offset')
    parser.add_argument('--end', required=True)
    parser.add_argument('--symbols', nargs='+', required=True)
    parser.add_argument('--dataset', choices=['live.quote', 'public.md_tick_snapshot'], default='live.quote')
    selected=parser.add_mutually_exclusive_group()
    selected.add_argument('--broker-profile')
    selected.add_argument('--broker-profile-file',help='Exported immutable profile for offline configuration replay')
    parser.add_argument('--broker-profile-version',type=int)
    setup=parser.add_mutually_exclusive_group()
    setup.add_argument('--profiles',help='JSON references for quote allocation/account profiles')
    setup.add_argument('--setup-file',help='Frozen allocation-account.json for offline configuration replay')
    parser.add_argument('--output',help='Save the existing report and frozen broker profile')
    args = parser.parse_args(argv)
    if bool(args.broker_profile)!=(args.broker_profile_version is not None):
        parser.error('Select an explicit broker profile key and version together')
    source=data_source
    if source is None:
        client = TimescaleDBClientManager()
        source = QuoteDataSource(client.reader, args.dataset, client.resolve_instruments(args.symbols))
    broker=libs.AngelBrokingBrokerage()
    frozen=None
    replay_receipt=None
    if args.broker_profile or args.broker_profile_file:
        from .definitions import repository
        from .profiles import read_profile,select_period
        if args.broker_profile_file:
            profile=json.loads(Path(args.broker_profile_file).read_text())
            if isinstance(profile,dict) and set(profile)=={'profile','instruments','start','end'}:
                replay_receipt=profile
                profile=replay_receipt['profile']
        else:
            repo=repository()
            try:
                profile=read_profile(repo,args.broker_profile,args.broker_profile_version)
            finally:
                repo.sql_alchemy_client_manager.engine.dispose()
        period=select_period(profile,args.start,args.end)
        if profile['profile_kind']!='quote_brokerage':
            raise ValueError('Quote execution requires a quote_brokerage profile')
        from .profiles import quote_instruments
        instruments=quote_instruments(source,args.symbols,profile['configuration']['scope'])
        broker=libs.AngelBrokingBrokerage(parameters=period['parameters'])
        frozen=dict(profile=profile,instruments=instruments,start=args.start,end=args.end)
        if replay_receipt is not None:
            from algoLibs.market_data.types import utc
            if (replay_receipt['instruments']!=frozen['instruments']
                    or utc(replay_receipt['start'])!=utc(args.start) or utc(replay_receipt['end'])!=utc(args.end)):
                raise ValueError('Quote replay frozen instrument identity or bounds differ')
    capital,buffer,max_tickers=100000.,1000.,5
    account_setup=None
    if args.profiles or args.setup_file:
        from .definitions import repository,canonical
        from .profiles import fields,load_references,quote_instruments,resolve_quote_setup
        from algoLibs.backtest.types import number
        from algoLibs.market_data.types import utc
        previous=None
        if args.setup_file:
            previous=json.loads(Path(args.setup_file).read_text())
            fields(previous,'schema profiles resolved instruments start end')
            if previous['schema']!='quote-allocation-account-v1':
                raise ValueError('Unsupported quote setup schema')
            profiles=previous['profiles']
        else:
            repo=repository()
            try:
                profiles=load_references(repo,args.profiles,kinds=('allocation','account'))
            finally:
                repo.sql_alchemy_client_manager.engine.dispose()
        resolved=resolve_quote_setup(profiles,args.start,args.end)
        instruments=None
        for envelope in profiles.values():
            instruments=quote_instruments(source,args.symbols,envelope['configuration']['scope'])
        account_setup=dict(schema='quote-allocation-account-v1',profiles=profiles,resolved=resolved,
                           instruments=instruments,start=args.start,end=args.end)
        if previous is not None and (canonical(previous['resolved'])!=canonical(resolved)
                or previous['instruments']!=instruments or utc(previous['start'])!=utc(args.start)
                or utc(previous['end'])!=utc(args.end)):
            raise ValueError('Frozen quote account setup or instrument identity/bounds differ')
        capital,buffer,max_tickers=number(resolved['initial_cash']),number(resolved['cash_buffer']),resolved['max_tickers']
    destination=Path(args.output) if args.output else None
    tenor = libs.Tenor(libs.RollRule.NOADJUST, None)
    strategy = MovingAverageStrategy('MovingAverageStrategy', 20, 50, backtest=True)
    backtest = libs.Backtest(args.symbols, datetime.fromisoformat(args.start.replace('Z', '+00:00')),
                            datetime.fromisoformat(args.end.replace('Z', '+00:00')), '5m', '1d',
                            strategy, capital, libs.NaiveAllocationStrategy(capital,buffer,max_tickers),
                            broker, tenor, 49, data_source=source)
    backtest.broker_profile=frozen
    backtest.allocation_account=account_setup
    context={}
    if frozen:context['broker_profile']=frozen
    if account_setup:context['allocation_account']=account_setup
    settings=dict(start=args.start,end=args.end,symbols=args.symbols,dataset=getattr(source,'dataset',args.dataset),
        instruments=getattr(source,'instruments',None),strategy=dict(model_id='moving_average',fast=20,slow=50),
        data_frequency='5m',batch_frequency='1d',last_n_points=49,initial_cash=str(capital),
        allocation=dict(model_id='legacy_naive_v1',cash_buffer=str(buffer),max_tickers=max_tickers),
        broker_model='angel_quote_v1',broker_parameters=broker.resolved_parameters)
    return _execute_quote(backtest,destination,settings,context)


@tracked_run('quote')
def _execute_quote(backtest,destination,quote_settings,report_context):
    """Export the existing quote Backtest's canonical reports and provenance."""
    import hashlib
    import zipfile
    from .execute_momentum_backtest import _json, source_snapshot
    from .definitions import canonical
    from ..spot_inputs import digest
    destination=Path(destination) if destination is not None else None
    final_destination=destination
    if destination is not None:
        import tempfile
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination=Path(tempfile.mkdtemp(prefix='.quote-run-',dir=destination.parent))
        bind_stage(destination)
        if report_context.get('broker_profile'):
            (destination/'broker-profile.json').write_text(canonical(report_context['broker_profile']))
        if report_context.get('allocation_account'):
            (destination/'allocation-account.json').write_text(canonical(report_context['allocation_account']))
        (destination/'quote-settings.json').write_text(canonical(quote_settings))
    code_id,code_files=source_snapshot()
    offset=len(getattr(backtest.data_source,'read_audit',[]))
    backtest.run()
    execution_complete()
    reads=getattr(backtest.data_source,'read_audit',[])[offset:]
    data_id='sha256:'+hashlib.sha256(_json(reads).encode()).hexdigest() if reads else None
    if source_snapshot()[0]!=code_id:raise ValueError('Source changed during quote execution')
    if destination is None:
        summary=None if backtest.portfolio.portfolio_data.empty else backtest.performance_report()
        finish_without_export(summary,data_id)
        return backtest
    research=backtest.research_report(context=report_context)
    (destination/'report.json').write_text(_json(backtest.performance_report()))
    (destination/'research.json').write_text(_json(research))
    (destination/'data-access.json').write_text(_json(dict(reads=reads,data_id=data_id,
        route='QuoteDataSource -> existing native repository reader',identity_kind='consumed native quote observations')))
    backtest.generate_report(destination/'report.xlsx',research=research)
    with zipfile.ZipFile(destination/'source.zip','w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,content in sorted(code_files.items()):
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(info,content)
    if source_snapshot()[0]!=code_id:raise ValueError('Source changed during quote export')
    files={p.name:digest(p) for p in destination.iterdir() if p.is_file()}
    (destination/'manifest.json').write_text(_json(dict(format='quote-run-v1',data_id=data_id,code_id=code_id,files=files)))
    (destination/'manifest.sha256').write_text(digest(destination/'manifest.json')+'\n')
    pin_publication(destination)
    destination.rename(final_destination)
    return backtest


if __name__ == '__main__':
    main()
