SQL SCHEMA: Database `mev_inspect_py`

CREATE TABLE alembic_version (
    version_num character varying(32) NOT NULL,
    PRIMARY KEY (version_num)
);

CREATE TABLE arbitrage_swaps (
    created_at timestamp without time zone DEFAULT now(),
    arbitrage_id character varying(1024) NOT NULL,
    swap_transaction_hash character varying(66) NOT NULL,
    swap_trace_address integer[] NOT NULL,
    PRIMARY KEY (arbitrage_id, swap_transaction_hash, swap_trace_address)
);

CREATE TABLE arbitrages (
    id character varying(256) NOT NULL,
    created_at timestamp without time zone DEFAULT now(),
    account_address character varying(256) NOT NULL,
    profit_token_address character varying(256) NOT NULL,
    block_number numeric NOT NULL,
    transaction_hash character varying(256) NOT NULL,
    start_amount numeric NOT NULL,
    end_amount numeric NOT NULL,
    profit_amount numeric NOT NULL,
    error character varying(256),
    protocols character varying(256)[] DEFAULT '{}'::character varying[],
    PRIMARY KEY (id)
);

CREATE TABLE blocks (
    block_number numeric NOT NULL,
    block_timestamp timestamp without time zone NOT NULL,
    PRIMARY KEY (block_number)
);

CREATE TABLE latest_block_update (
    block_number numeric NOT NULL,
    updated_at timestamp without time zone DEFAULT now(),
    PRIMARY KEY (block_number)
);

CREATE TABLE liquidations (
    created_at timestamp without time zone DEFAULT now(),
    liquidated_user character varying(256) NOT NULL,
    liquidator_user character varying(256) NOT NULL,
    debt_token_address character varying(256) NOT NULL,
    debt_purchase_amount numeric NOT NULL,
    received_amount numeric NOT NULL,
    protocol character varying(256),
    transaction_hash character varying(66) NOT NULL,
    trace_address character varying(256) NOT NULL,
    block_number numeric NOT NULL,
    received_token_address character varying(256),
    error character varying(256),
    PRIMARY KEY (transaction_hash, trace_address)
);

CREATE TABLE mev_summary (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    block_timestamp timestamp without time zone NOT NULL,
    protocol character varying(256),
    transaction_hash character varying(66) NOT NULL,
    type character varying(256) NOT NULL,
    gross_profit_usd numeric,
    miner_payment_usd numeric,
    gas_used numeric NOT NULL,
    gas_price numeric NOT NULL,
    coinbase_transfer numeric NOT NULL,
    gas_price_with_coinbase_transfer numeric NOT NULL,
    miner_address character varying(256) NOT NULL,
    base_fee_per_gas numeric NOT NULL,
    error character varying(256),
    protocols character varying(256)[] DEFAULT '{}'::character varying[]
);

CREATE TABLE miner_payments (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    transaction_index numeric NOT NULL,
    miner_address character varying(256) NOT NULL,
    coinbase_transfer numeric NOT NULL,
    base_fee_per_gas numeric NOT NULL,
    gas_price numeric NOT NULL,
    gas_price_with_coinbase_transfer numeric NOT NULL,
    gas_used numeric NOT NULL,
    transaction_to_address character varying(256),
    transaction_from_address character varying(256),
    PRIMARY KEY (block_number, transaction_hash)
);

CREATE TABLE nft_trades (
    created_at timestamp without time zone DEFAULT now(),
    abi_name character varying(1024) NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    transaction_position numeric NOT NULL,
    block_number numeric NOT NULL,
    trace_address character varying(256) NOT NULL,
    protocol character varying(256) NOT NULL,
    error character varying(256),
    seller_address character varying(256) NOT NULL,
    buyer_address character varying(256) NOT NULL,
    payment_token_address character varying(256) NOT NULL,
    payment_amount numeric NOT NULL,
    collection_address character varying(256) NOT NULL,
    token_id numeric NOT NULL,
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE TABLE prices (
    "timestamp" timestamp without time zone NOT NULL,
    usd_price numeric NOT NULL,
    token_address character varying(256) NOT NULL,
    PRIMARY KEY (token_address, "timestamp")
);

CREATE TABLE punk_bid_acceptances (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    trace_address character varying(256) NOT NULL,
    from_address character varying(256) NOT NULL,
    punk_index numeric NOT NULL,
    min_price numeric NOT NULL,
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE TABLE punk_bids (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    trace_address character varying(256) NOT NULL,
    from_address character varying(256) NOT NULL,
    punk_index numeric NOT NULL,
    price numeric NOT NULL,
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE TABLE punk_snipes (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    trace_address character varying(256) NOT NULL,
    from_address character varying(256) NOT NULL,
    punk_index numeric NOT NULL,
    min_acceptance_price numeric NOT NULL,
    acceptance_price numeric NOT NULL,
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE TABLE sandwiched_swaps (
    created_at timestamp without time zone DEFAULT now(),
    sandwich_id character varying(1024) NOT NULL,
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    trace_address integer[] NOT NULL,
    PRIMARY KEY (sandwich_id, block_number, transaction_hash, trace_address)
);

CREATE TABLE sandwiches (
    id character varying(256) NOT NULL,
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    sandwicher_address character varying(256) NOT NULL,
    frontrun_swap_transaction_hash character varying(256) NOT NULL,
    frontrun_swap_trace_address integer[] NOT NULL,
    backrun_swap_transaction_hash character varying(256) NOT NULL,
    backrun_swap_trace_address integer[] NOT NULL,
    profit_token_address character varying(256),
    profit_amount numeric,
    PRIMARY KEY (id)
);

CREATE TABLE swaps (
    created_at timestamp without time zone DEFAULT now(),
    abi_name character varying(1024) NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    block_number numeric NOT NULL,
    protocol character varying(256),
    contract_address character varying(256) NOT NULL,
    from_address character varying(256) NOT NULL,
    to_address character varying(256) NOT NULL,
    token_in_address character varying(256) NOT NULL,
    token_in_amount numeric NOT NULL,
    token_out_address character varying(256) NOT NULL,
    token_out_amount numeric NOT NULL,
    trace_address integer[] NOT NULL,
    error character varying(256),
    transaction_position numeric,
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE TABLE tokens (
    token_address character varying(256) NOT NULL,
    decimals numeric NOT NULL,
    PRIMARY KEY (token_address)
);

CREATE TABLE transfers (
    created_at timestamp without time zone DEFAULT now(),
    block_number numeric NOT NULL,
    transaction_hash character varying(66) NOT NULL,
    trace_address integer[] NOT NULL,
    protocol character varying(256),
    from_address character varying(256) NOT NULL,
    to_address character varying(256) NOT NULL,
    token_address character varying(256) NOT NULL,
    amount numeric NOT NULL,
    error character varying(256),
    PRIMARY KEY (block_number, transaction_hash, trace_address)
);

CREATE INDEX arbitrage_swaps_swaps_idx ON arbitrage_swaps USING btree (swap_transaction_hash, swap_trace_address);

CREATE INDEX ik_sandwiched_swaps_secondary ON sandwiched_swaps USING btree (block_number, transaction_hash, trace_address);

CREATE INDEX ik_sandwiches_backrun ON sandwiches USING btree (block_number, backrun_swap_transaction_hash, backrun_swap_trace_address);

CREATE INDEX ik_sandwiches_frontrun ON sandwiches USING btree (block_number, frontrun_swap_transaction_hash, frontrun_swap_trace_address);

ALTER TABLE ONLY arbitrage_swaps
    ADD CONSTRAINT arbitrage_swaps_arbitrage_id_fkey FOREIGN KEY (arbitrage_id) REFERENCES arbitrages(id) ON DELETE CASCADE;

ALTER TABLE ONLY sandwiched_swaps
    ADD CONSTRAINT sandwiched_swaps_sandwich_id_fkey FOREIGN KEY (sandwich_id) REFERENCES sandwiches(id) ON DELETE CASCADE;
'''
DB_CONFIG_INSPECT_PY = {
    "host": "localhost",
    "port": "34141",
    "dbname": "mev_inspect_py",
    "user": "mev_inspect_py",
}